import json
import os
import pathlib
import shlex
import subprocess
import sys

import pytest
import yaml
from box import Box

from netsim import augment
from netsim.providers import get_provider_module
from netsim.providers.c9s import kubernetes_name
from netsim.utils import log, templates
from netsim.utils import read as _read

TOPOLOGY = pathlib.Path(__file__).parents[2] / 'topology' / 'input' / 'c9s-provider.yml'

@pytest.fixture
def topology() -> Box:
  log.init_log_system(header=False)
  topology = _read.load(str(TOPOLOGY),relative_topo_name=True,user_defaults=[])
  augment.main.transform(topology)
  augment.config.make_paths_absolute(topology.defaults.paths)
  return topology

def test_c9s_topology_file(topology: Box, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  assert topology.groups
  topology.defaults.providers.clab.batch_size = 1   # The c9s provider must not create the containerlab batches

  monkeypatch.chdir(tmp_path)                       # The provider creates the node files in the current directory
  get_provider_module(topology,'c9s').create(topology,'clab.yml')
  c_nodes = yaml.safe_load((tmp_path / 'clab.yml').read_text())['topology']['nodes']
  assert not [ n_name for n_name,n_data in c_nodes.items() if 'stages' in n_data ]
  assert c_nodes['h1']['restart-policy'] == 'always'
  assert c_nodes['h2']['restart-policy'] == 'unless-stopped'
  assert not [ b for n_data in c_nodes.values() for b in n_data.get('binds',[]) if b.endswith(':/etc/hosts') ]

def test_c9s_config_templates(topology: Box, tmp_path: pathlib.Path) -> None:
  h1 = topology.nodes.h1
  p_path = get_provider_module(topology,'c9s').get_full_template_path(topology)
  for module in ('initial','routing'):              # The Linux container templates, not the VM templates
    t_path = templates.find_provider_template(h1,module,topology,provider_path=p_path)
    assert t_path and pathlib.Path(t_path).parts[-2:] == (module,'linux-clab.j2')

  (tmp_path / 'initial').mkdir()                    # A c9s template replaces the clab template
  (tmp_path / 'initial' / 'linux-c9s.j2').write_text('#!/bin/sh\n')
  topology.defaults.paths.templates.dirs = [ str(tmp_path) ] + topology.defaults.paths.templates.dirs
  t_path = templates.find_provider_template(h1,'initial',topology,provider_path=p_path)
  assert t_path == str(tmp_path / 'initial' / 'linux-c9s.j2')

def test_c9s_kubernetes_names() -> None:
  names = [ 'R_1', 'a__b', '_r2', 'r1_', '_1r', 'Lab-X' ]
  assert [ kubernetes_name(n) for n in names ] == [ 'r-1', 'a-b', 'r2', 'r1', 'clab-1r', 'lab-x' ]

# A containerlab stand-in: it records its arguments, runs the --cmd argument on this host (as
# containerlab exec runs it in the node) with the stdin it gets (cut to FAKE_STDIN_LIMIT bytes when
# set, to simulate a truncated stream), and passes the output and the return code of the command
# through, as containerlab exec does with --stdin
FAKE_CONTAINERLAB = """#!{python}
import json, os, shlex, subprocess, sys
with open(os.environ['FAKE_CLAB_LOG'],'a') as f:
  f.write(json.dumps(sys.argv[1:]) + '\\n')
cmd = sys.argv[sys.argv.index('--cmd') + 1]
data = sys.stdin.read() if '--stdin' in sys.argv else ''
limit = int(os.environ.get('FAKE_STDIN_LIMIT','0') or 0)
if limit:
  data = data[:limit]
run = subprocess.run(shlex.split(cmd),input=data,capture_output=True,text=True)
sys.stdout.write(run.stdout)
sys.stderr.write(run.stderr)
sys.exit(run.returncode)
"""

@pytest.fixture
def fake_containerlab(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
  bin_dir = tmp_path / 'bin'
  bin_dir.mkdir()
  (bin_dir / 'containerlab').write_text(FAKE_CONTAINERLAB.format(python=sys.executable))
  (bin_dir / 'containerlab').chmod(0o755)
  log_file = tmp_path / 'clab-calls.log'
  monkeypatch.setenv('PATH', f"{bin_dir}{os.pathsep}{os.environ.get('PATH','')}")
  monkeypatch.setenv('FAKE_CLAB_LOG', str(log_file))
  monkeypatch.delenv('FAKE_STDIN_LIMIT', raising=False)
  return log_file

def last_call(log_file: pathlib.Path) -> list:
  return json.loads(log_file.read_text().splitlines()[-1])

def test_c9s_exec_command(topology: Box, tmp_path: pathlib.Path, fake_containerlab: pathlib.Path) -> None:
  provider = get_provider_module(topology,'c9s')
  cmd = provider.exec_command(topology.nodes.h1,topology,[ 'sh','-c','echo out; echo err >&2; exit 3' ])
  status = subprocess.run(cmd,capture_output=True,text=True,check=False,cwd=tmp_path,stdin=subprocess.DEVNULL)
  assert status.returncode == 3                       # The return code of the command
  assert status.stdout == 'out\n'                     # The output of the command, unchanged
  assert status.stderr == 'err\n'

  call = last_call(fake_containerlab)
  assert call[:2] == ['--runtime','c9s']             # The containerlab c9s runtime
  assert f'containerlab={kubernetes_name(topology.name)}' in call
  assert '--stdin' in call and '--tty' not in call
  assert f'containerlab={topology.name}' in call     # The lab and the node are the containerlab labels
  assert 'clab-node-name=h1' in call
  assert shlex.split(call[call.index('--cmd')+1]) == [ 'sh','-c','echo out; echo err >&2; exit 3' ]

@pytest.mark.parametrize('lab_name,k8s_lab', [ ('C9sTest','c9stest'), ('C9s_Test','c9s-test') ])
def test_c9s_labels_use_kubernetes_lab_name(topology: Box, fake_containerlab: pathlib.Path,
                                            lab_name: str, k8s_lab: str) -> None:
  provider = get_provider_module(topology,'c9s')
  topology.name = lab_name                            # The c9s runtime names the lab in Kubernetes form
  cmd = provider.exec_command(topology.nodes.h1,topology,[ 'true' ])
  subprocess.run(cmd,capture_output=True,text=True,check=False,stdin=subprocess.DEVNULL)
  call = last_call(fake_containerlab)
  assert f'containerlab={k8s_lab}' in call
  assert 'clab-node-name=h1' in call                 # ... and the node keeps the name of the topology

def test_c9s_exec_does_not_wait_for_stdin(topology: Box, tmp_path: pathlib.Path, fake_containerlab: pathlib.Path) -> None:
  provider = get_provider_module(topology,'c9s')
  cmd = provider.exec_command(topology.nodes.h1,topology,[ 'sh','-c','cat; echo done' ])
  proc = subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,cwd=tmp_path)
  try:
    assert proc.wait(timeout=20) == 0                # An open stdin pipe that never ends must not block the command
    assert proc.stdout.read() == 'done\n'
  finally:
    proc.stdin.close()

def test_c9s_exec_quoting(topology: Box, tmp_path: pathlib.Path, fake_containerlab: pathlib.Path) -> None:
  provider = get_provider_module(topology,'c9s')
  args = [ 'sh','-c','printf "%s\\n" "$0" "$1"', 'a b', "it's" ]   # A space and a quote in the arguments
  status = subprocess.run(provider.exec_command(topology.nodes.h1,topology,args),
                          capture_output=True,text=True,check=False,cwd=tmp_path,stdin=subprocess.DEVNULL)
  assert status.returncode == 0
  assert status.stdout == 'a b\nit\'s\n'

def test_c9s_copy_command(topology: Box, tmp_path: pathlib.Path, fake_containerlab: pathlib.Path) -> None:
  provider = get_provider_module(topology,'c9s')
  src = tmp_path / 'cfg.sh'
  src.write_text('#!/bin/sh\necho configured\n')
  src.chmod(0o750)
  dst = tmp_path / 'node' / 'cfg-100-initial.sh'
  (tmp_path / 'node').mkdir()

  cmd = provider.copy_command(topology.nodes.h1,topology,str(src),str(dst))
  status = subprocess.run(cmd,capture_output=True,text=True,check=False,cwd=tmp_path)
  assert status.returncode == 0
  assert dst.read_text() == src.read_text()           # The file content, streamed over stdin
  assert dst.stat().st_mode & 0o777 == 0o750          # ... with the mode of the source file
  assert '--stdin' in last_call(fake_containerlab)

def test_c9s_copy_quoting(topology: Box, tmp_path: pathlib.Path, fake_containerlab: pathlib.Path) -> None:
  provider = get_provider_module(topology,'c9s')
  (tmp_path / 'my dir').mkdir()
  src = tmp_path / 'my dir' / "it's.sh"
  src.write_text('echo quoted\n')
  dst = tmp_path / 'node dir' / "it's cfg.sh"
  (tmp_path / 'node dir').mkdir()
  status = subprocess.run(provider.copy_command(topology.nodes.h1,topology,str(src),str(dst)),
                          capture_output=True,text=True,check=False,cwd=tmp_path)
  assert status.returncode == 0
  assert dst.read_text() == 'echo quoted\n'

def test_c9s_copy_detects_truncated_stream(topology: Box, tmp_path: pathlib.Path,
                                           fake_containerlab: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  provider = get_provider_module(topology,'c9s')
  src = tmp_path / 'cfg.sh'
  src.write_text('echo a long configuration script\n' * 10)
  dst = tmp_path / 'cfg-copy.sh'
  cmd = provider.copy_command(topology.nodes.h1,topology,str(src),str(dst))
  monkeypatch.setenv('FAKE_STDIN_LIMIT','20')          # The stream ends after 20 bytes
  status = subprocess.run(cmd,capture_output=True,text=True,check=False,cwd=tmp_path)
  assert status.returncode != 0                        # A copy that is not complete fails
  assert dst.read_text() != src.read_text()

def test_c9s_interactive_shell(topology: Box) -> None:
  provider = get_provider_module(topology,'c9s')
  cmd = provider.exec_command(topology.nodes.h1,topology,[ 'bash','-il' ],interactive=True)
  assert cmd[0] == 'containerlab'                     # Attached to the terminal: no shell wrapper
  assert '--stdin' in cmd and '--tty' in cmd
  assert shlex.split(cmd[cmd.index('--cmd')+1]) == [ 'bash','-il' ]

def test_c9s_command_in_terminal(topology: Box) -> None:
  provider = get_provider_module(topology,'c9s')
  cmd = provider.exec_command(topology.nodes.h1,topology,[ 'sh','-il','-c','vtysh' ],interactive=True)
  assert cmd[0] == 'containerlab'                     # A command in a terminal (vtysh) gets the terminal and its input
  assert '--stdin' in cmd and '--tty' in cmd

def test_c9s_failing_config_script(topology: Box, tmp_path: pathlib.Path, fake_containerlab: pathlib.Path) -> None:
  provider = get_provider_module(topology,'c9s')
  script = tmp_path / 'cfg-100-initial.sh'
  script.write_text('#!/bin/sh\necho broken >&2\nexit 1\n')
  script.chmod(0o755)
  node = topology.nodes.h1
  node.c9s.config_templates = [ Box({ 'source': 'initial', 'mode': 'sh', 'target': str(script) }) ]
  node._deploy = Box({})
  provider.deploy_node_config(node,topology,[ 'initial' ])
  assert 'initial' in node._deploy.failed
  assert 'success' not in node._deploy or 'initial' not in node._deploy.success

def test_c9s_config_mode_guard(topology: Box, fake_containerlab: pathlib.Path) -> None:
  provider = get_provider_module(topology,'c9s')
  node = topology.nodes.h1
  node.c9s.config_templates = [ Box({ 'source': 'initial', 'mode': 'sh', 'target': '/etc/cfg.sh' }) ]
  node._deploy = Box({})
  provider.deploy_node_config(node,topology,[ 'initial','bgp' ])   # 'bgp' has no sh or cp_sh script: an error, not a skipped deployment
  assert 'bgp' in node._deploy.failed
  assert 'initial' in node._deploy.failed            # Nothing is deployed for the node when a module can't be
  assert not fake_containerlab.exists()               # ... and no containerlab command ran for it

def test_c9s_truncated_copy_fails_config_deployment(topology: Box, tmp_path: pathlib.Path,
                                                    fake_containerlab: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  provider = get_provider_module(topology,'c9s')
  (tmp_path / 'node_files' / 'h1').mkdir(parents=True)
  (tmp_path / 'node_files' / 'h1' / 'initial').write_text('echo configured\n' * 5)
  node = topology.nodes.h1
  node.c9s.config_templates = [ Box({ 'source': 'initial', 'mode': 'cp_sh', 'target': '/etc/cfg-100-initial.sh' }) ]
  node._deploy = Box({})
  monkeypatch.chdir(tmp_path)
  monkeypatch.setenv('FAKE_STDIN_LIMIT','5')          # The copy gets 5 bytes of a longer script
  provider.deploy_node_config(node,topology,[ 'initial' ])
  assert 'initial' in node._deploy.failed            # The containerlab method only logs this, so the provider records it
  assert 'initial' not in node._deploy.get('success',[])

def test_c9s_keeps_status_recorded_by_netlab(topology: Box, fake_containerlab: pathlib.Path) -> None:
  provider = get_provider_module(topology,'c9s')
  node = topology.nodes.h1
  node.c9s.config_templates = []
  node._deploy = Box({ 'success': [ 'bgp' ] })       # Deployed by another method (netmiko) before this call
  provider.deploy_node_config(node,topology,[ 'bgp' ])
  assert 'bgp' in node._deploy.success
  assert 'bgp' not in node._deploy.get('failed',[])
  assert not fake_containerlab.exists()


# A lab with an SSH-managed device (cat8000v) and a container (linux); the ssh_service_names setting
# is added for the tests that need it
SSH_TOPOLOGY = """
name: %s
provider: c9s
%s
nodes:
%s  r1:
    device: cat8000v
  h1:
    device: linux
links:
- r1-h1
"""

def load_ssh_topology(tmp_path: pathlib.Path, setting: str, lab: str = 'ssh-lab') -> Box:
  log.init_log_system(header=False)
  (tmp_path / 'ssh-lab.yml').write_text(SSH_TOPOLOGY % (lab,setting,''))
  topology = _read.load(str(tmp_path / 'ssh-lab.yml'),relative_topo_name=True,user_defaults=[])
  augment.main.transform(topology)
  augment.config.make_paths_absolute(topology.defaults.paths)
  return topology

def inventory_host(topology: Box, name: str) -> Box:
  from netsim.outputs import common as outputs_common
  return outputs_common.adjust_inventory_host(topology.nodes[name],topology.defaults,group_vars=True)

def test_c9s_ssh_service_names_off_keeps_management_address(tmp_path: pathlib.Path) -> None:
  topology = load_ssh_topology(tmp_path,'')
  assert topology.name == 'ssh-lab'
  assert 'ssh_host' not in topology.nodes.r1
  assert inventory_host(topology,'r1').ansible_host == topology.nodes.r1.mgmt.ipv4

def test_c9s_ssh_service_names_on_uses_service_name(tmp_path: pathlib.Path) -> None:
  topology = load_ssh_topology(tmp_path,'defaults.providers.c9s.ssh_service_names: true')
  r1_name = 'r1.c9s-ssh-lab.svc.cluster.local'        # node name, then the lab namespace c9s-<lab>
  assert topology.nodes.r1.ssh_host == r1_name
  assert inventory_host(topology,'r1').ansible_host == r1_name
  assert topology.nodes.r1.mgmt.ipv4 != r1_name and topology.nodes.r1.mgmt.ipv4   # mgmt.ipv4 is not overwritten
  assert inventory_host(topology,'r1').ansible_host != topology.nodes.r1.mgmt.ipv4
  assert 'ssh_host' not in topology.nodes.h1          # The container keeps the containerlab connection

def test_c9s_ssh_service_names_name_limits(tmp_path: pathlib.Path) -> None:
  # netlab limits lab and node names to 16 characters, which keeps the namespace and the Service names
  # within the 63-character DNS label limit
  (tmp_path / 'max').mkdir()
  topology = load_ssh_topology(tmp_path / 'max','defaults.providers.c9s.ssh_service_names: true',lab='l' * 16)
  assert len(topology.nodes.r1.ssh_host.split('.')[0]) <= 63     # The Service name
  assert len(topology.nodes.r1.ssh_host.split('.')[1]) <= 63     # The namespace
  (tmp_path / 'long').mkdir()
  with pytest.raises(SystemExit):                                # A 17-character lab name is not accepted by netlab
    load_ssh_topology(tmp_path / 'long','defaults.providers.c9s.ssh_service_names: true',lab='l' * 17)

def test_c9s_ssh_guard_depends_on_setting(topology: Box, tmp_path: pathlib.Path,
                                          fake_containerlab: pathlib.Path) -> None:
  off = load_ssh_topology(tmp_path,'')
  provider = get_provider_module(off,'c9s')
  node = off.nodes.r1
  node._deploy = Box({})
  provider.deploy_node_config(node,off,[ 'bgp' ])     # No sh or cp_sh script for bgp: an error when the setting is off
  assert 'bgp' in node._deploy.failed
  assert not fake_containerlab.exists()

  on_dir = tmp_path / 'on'
  on_dir.mkdir()
  on = load_ssh_topology(on_dir,'defaults.providers.c9s.ssh_service_names: true')
  provider = get_provider_module(on,'c9s')
  node = on.nodes.r1
  node._deploy = Box({})
  provider.deploy_node_config(node,on,[ 'bgp' ])      # With the setting, netlab's Ansible and netmiko runs deploy it
  assert 'bgp' not in node._deploy.get('failed',[])
  assert not fake_containerlab.exists()
