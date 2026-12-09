#
# clabernetes provider module: deploys the containerlab topology into a Kubernetes
# cluster with the containerlab c9s runtime
#
import argparse
import json
import os
import re
import shlex
import typing

from box import Box

from ..augment import devices, links
from ..cli import external_commands
from ..data import append_to_list, get_empty_box
from ..utils import log
from . import PRINT_LOCK, _Provider
from .clab import Containerlab, binds, configs, labops

RUNTIME_FILES: typing.Final[typing.List[str]] = [ '/etc/hosts', '/etc/hostname', '/etc/resolv.conf' ]
SUPPORTED_HINT: typing.Final[str] = \
  'The c9s provider supports netlab create, up, down, status, connect, exec, and the sh and cp_sh configuration scripts'

"""
Change a lab or node name into the Kubernetes name the containerlab c9s runtime uses: lowercase,
a dash instead of every run of other characters, no leading or trailing dashes, and starting with
a letter
"""
def kubernetes_name(name: str) -> str:
  k_name = re.sub('[^a-z0-9-]+','-',name.lower()).strip('-')
  return 'clab-' + k_name if k_name[:1].isdigit() else k_name

"""
The name of the Kubernetes Service that clabernetes creates for an SSH-managed node: the node name in
Kubernetes form, in the lab namespace (c9s-<lab>). The name assumes the cluster domain cluster.local
"""
def service_name(node_name: str, topology: Box) -> str:
  return f'{kubernetes_name(node_name)}.c9s-{kubernetes_name(topology.name)}.svc.cluster.local'

def not_supported(action: str) -> typing.NoReturn:
  log.fatal(
    f'The c9s provider cannot {action} yet',
    module='c9s',
    more_hints=[ SUPPORTED_HINT ],
    doc_url='labs/c9s/#c9s-limitations')

def recorded_deploy_status(node: Box, item: str) -> bool:
  """
  True when the configuration deployment of the module is recorded as successful, failed, or startup
  """
  deploy = node.get('_deploy',{})
  return any(item in deploy.get(kw,[]) for kw in ('success','failed','startup'))

class Clabernetes(Containerlab):

  """
  containerlab implements stub links with dummy interfaces and links with more than two nodes
  with bridges. clabernetes supports neither, so we can use only the point-to-point links between
  managed nodes (a link to an unmanaged node becomes a stub link) and the stub links turned into
  loopbacks. The containerlab c9s runtime also changes the node names into Kubernetes names, which
  must be unique
  """
  def post_transform(self, topology: Box) -> None:
    for link in topology.get('links',[]):
      m_count = len([ intf for intf in link.interfaces if not topology.nodes[intf.node].get('unmanaged',False) ])
      if link.type in links.VIRTUAL_INTERFACE_TYPES or not m_count or (link.node_count == 2 and m_count == 2):
        continue
      if link.node_count > 2:
        l_name = f'Multi-access link {link._linkname}'
      elif link.node_count == 1:
        l_name = f'Stub link {link._linkname}'
      else:
        l_name = f'Link {link._linkname} with an unmanaged node'
      log.error(
        f'{l_name} cannot be used with the c9s provider',
        category=log.IncorrectValue,
        module='c9s',
        doc_url='labs/c9s/#c9s-limitations')

    k_names: typing.Dict[str,str] = {}
    for n_name,n_data in topology.nodes.items():
      if n_data.get('unmanaged',False):
        continue
      k_name = self.get_node_name(n_name,topology)
      if k_name in k_names:
        log.error(
          f'Nodes {k_names[k_name]} and {n_name} would get the same Kubernetes name {k_name}',
          more_hints=[ 'The containerlab c9s runtime changes the node names into Kubernetes names' ],
          category=log.IncorrectValue,
          module='c9s',
          doc_url='labs/c9s/#c9s-limitations')
      k_names[k_name] = n_name

  def node_post_transform(self, node: Box, topology: Box) -> None:
    super().node_post_transform(node,topology)
    if self.uses_service_names(topology) and self.is_ssh_node(node,topology):
      node.ssh_host = service_name(node.name,topology)  # Inventory and SSH connections use the Service; mgmt.ipv4 stays
    c_targets = [ item.target for item in node.get(f'{self.provider}.config_templates',[]) ]
    for item in node.get(f'{self.provider}.binds',[]):
      if item.get('target') not in RUNTIME_FILES or item.target in c_targets:
        continue                                          # The clab code reports binds colliding with templates
      log.error(
        f'Node {node.name} cannot map {item.source} into {item.target}',
        more_hints=[ f'clabernetes manages {", ".join(RUNTIME_FILES)} in the containers' ],
        category=log.IncorrectValue,
        module='c9s',
        doc_url='labs/c9s/#c9s-limitations')

    for kw in ('config_templates','binds'):               # clabernetes rejects binds onto the runtime files
      if f'{self.provider}.{kw}' in node:
        n_list = node[self.provider][kw]
        node[self.provider][kw] = [ item for item in n_list if item.get('target') not in RUNTIME_FILES ]

    c9s_kind = node.get(f'{self.provider}.kind',node.device)
    if c9s_kind == 'linux' and f'{self.provider}.restart-policy' not in node:
      node[self.provider]['restart-policy'] = 'always'    # clab.j2 would set it to 'no', which clabernetes rejects

    ns_list = [ item.source for item in configs.get_templates_with_mode(node,self.provider,'ns') ]
    if ns_list:
      log.error(
        f'Node {node.name} uses configuration scripts executed in the container network namespace' +
        f' ({", ".join(ns_list)})',
        more_hints=[ 'The c9s provider cannot access the network namespaces of containers running in Kubernetes' ],
        category=log.IncorrectValue,
        module='c9s',
        doc_url='labs/c9s/#c9s-limitations')

    tc_list = [ intf.ifname for intf in node.interfaces if 'tc' in intf ]
    if tc_list:
      log.error(
        f'Node {node.name} uses traffic control (tc) on {", ".join(tc_list)}',
        more_hints=[ 'The c9s provider does not support traffic control yet' ],
        category=log.IncorrectValue,
        module='c9s',
        doc_url='labs/c9s/#c9s-limitations')

  """
  Create the containerlab topology file without the containerlab batches and stages (clabernetes
  does not support them, so we skip the Containerlab.create method adding them)
  """
  def create(self, topology: Box, fname: typing.Optional[str]) -> None:
    _Provider.create(self,topology,fname)

  """
  The lab runs in the Kubernetes cluster: there are no bridges, kernel modules, or OVS installation
  to check or set up on the local host (this is the Containerlab method without the OVS check)
  """
  def post_configuration_create(self, topology: Box) -> None:
    for n in topology.nodes.values():
      if devices.get_provider(n,topology.defaults) != self.provider:
        continue
      binds.check_node_binds(n,self.provider)
      configs.generate_startup_config(n,self.provider)

  """
  The containerlab commands that don't specify the runtime (for example, the container health
  check) have to use the c9s runtime
  """
  def pre_start_lab(self, topology: Box) -> None:
    os.environ['CLAB_RUNTIME'] = 'c9s'

  def pre_stop_lab(self, topology: Box) -> None:
    os.environ['CLAB_RUNTIME'] = 'c9s'

  def post_stop_lab(self, topology: Box) -> None:
    pass

  def get_lab_status(self,collect_status: dict) -> Box:
    stat_box = get_empty_box()
    try:
      status = external_commands.run_command(
                  'containerlab --runtime c9s inspect --all --format json',
                  check_result=True,
                  ignore_errors=True,
                  return_stdout=True,
                  run_always=True)
      if not isinstance(status,str):
        return stat_box

      for lab_data in json.loads(status).values():
        for c_data in lab_data:
          c_state = c_data.get('state','')
          c_status = c_data.get('status','')
          stat_box[c_data['name']].status = f'{c_state} ({c_status})' if c_status and c_status != c_state else c_state
          stat_box[c_data['name']].image = c_data.get('image','')
    except Exception as ex:
      log.error('Cannot get clabernetes lab status',category=log.FatalError,module='c9s',more_data=str(ex))

    return stat_box

  """
  With the ssh_service_names setting, the SSH-managed devices (the nodes that do not use the docker
  connection) are reached with the name of the Service that clabernetes creates for them
  """
  def uses_service_names(self, topology: Box) -> bool:
    return bool(topology.defaults.providers[self.provider].get('ssh_service_names',False))

  def is_ssh_node(self, node: Box, topology: Box) -> bool:
    return devices.get_node_group_var(node,'ansible_connection',topology.defaults) not in (None,'docker')

  """
  The containerlab c9s runtime names the lab nodes <lab>-<node> regardless of the containerlab
  prefix, and changes the lab and node names into Kubernetes names
  """
  def get_node_name(self, node: str, topology: Box) -> str:
    return f'{kubernetes_name(topology.name)}-{kubernetes_name(node)}'

  def validate_node_image(self, node: Box, topology: Box) -> None:
    pass                                                  # The Kubernetes cluster pulls the images

  """
  containerlab exec runs the command in the node that the labels select, and with --stdin it passes
  the output and the return code of the command through. --stdin waits for the end of stdin, so a
  command that runs without a terminal gets /dev/null as input. In a terminal (netlab connect, with
  or without a command, and netlab exec) the command gets the terminal and its input (--tty)
  """
  def exec_command(
        self, node: Box, topology: Box,
        cmd: list, interactive: bool = False, container: typing.Optional[str] = None) -> list:
    if interactive:
      return self.containerlab_exec_args(node,topology,[ '--stdin','--tty' ],cmd)
    c_args = self.containerlab_exec_args(node,topology,[ '--stdin' ],cmd)
    return [ 'sh','-c', f'exec {shlex.join(c_args)} </dev/null' ]

  """
  The configuration files are copied into the node by the same command, which reads them from
  stdin. The command fails if the copy is not complete (the byte count differs), and it gives the
  copy the mode of the source file (as docker cp does)
  """
  def copy_command(self, node: Box, topology: Box, src: str, dst: str) -> list:
    st = os.stat(src)
    q_dst = shlex.quote(dst)
    script = f'cat > {q_dst} && test "$(wc -c < {q_dst})" -eq {st.st_size} && chmod {st.st_mode & 0o777:o} {q_dst}'
    c_args = self.containerlab_exec_args(node,topology,[ '--stdin' ],['sh','-c',script])
    return [ 'sh','-c', f'exec {shlex.join(c_args)} < {shlex.quote(src)}' ]

  """
  The lab and the node are found with the labels the c9s runtime sets: the lab name in Kubernetes
  form (kubernetes_name: the topology name C9sTest becomes c9stest, the name of the lab in the
  cluster) and the node name as it is in the topology (R_1 keeps its name in the label)
  """
  def containerlab_exec_args(self, node: Box, topology: Box, flags: list, cmd: list) -> list:
    lab_topo = labops.get_topology_file(topology,self.provider)
    c_args = [ 'containerlab','--runtime','c9s','--log-level','error','exec','--topo',lab_topo,
               '--label',f'containerlab={kubernetes_name(topology.name)}','--label',f'clab-node-name={node.name}' ]
    return c_args + flags + [ '--cmd',shlex.join(cmd) ]

  """
  netlab deploys the configuration with the sh and cp_sh scripts (and the startup configuration).
  The modules that need other configuration modes (for example, Ansible) are not supported, so
  their deployment fails instead of being skipped
  """
  def deploy_node_config(self, node: Box, topology: Box, deploy_list: list) -> None:
    pending = [ item for item in deploy_list if not recorded_deploy_status(node,item) ]  # netlab may have deployed some (netmiko) already
    modes = { item.get('source'): item.get('mode') for item in node.get(f'{self.provider}.config_templates',[]) }
    unsupported = [ item for item in pending if modes.get(item) not in ('sh','cp_sh','startup') ]
    ssh_hint = [ 'SSH-managed devices need defaults.providers.c9s.ssh_service_names: true' ] \
                 if self.is_ssh_node(node,topology) else []
    if 'ssh_host' in node:                              # SSH-managed device: netlab's Ansible and netmiko runs deploy the other modules
      pending = [ item for item in pending if item not in unsupported ]
      unsupported = []
    if not unsupported:
      super().deploy_node_config(node,topology,pending)
      for item in pending:                                 # The containerlab method only logs a failed copy: count it as failed
        if not recorded_deploy_status(node,item):
          append_to_list(node._deploy,'failed',item)
      return

    with PRINT_LOCK:
      log.error(
        f'The c9s provider cannot deploy the configuration of {node.name} yet ({", ".join(unsupported)})',
        category=log.FatalError,
        module='c9s',
        more_hints=[ SUPPORTED_HINT ] + ssh_hint,
        doc_url='labs/c9s/#c9s-limitations')
    for item in pending:
      append_to_list(node._deploy,'failed',item)

  """
  The c9s provider cannot capture packets, set traffic control, or control individual nodes yet
  """
  def capture_command(self, node: Box, topology: Box, args: argparse.Namespace) -> list:
    not_supported('capture packets')

  def control_node(self, node: Box, topology: Box, action: str) -> bool:
    not_supported('control individual lab nodes')

  def set_tc(self, node: Box, topology: Box, intf: Box, error: bool = True) -> None:
    not_supported('set traffic control')
