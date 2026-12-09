(lab-c9s)=
# Using clabernetes with *netlab*

[clabernetes](https://containerlab.dev/manual/clabernetes/) (c9s) runs _containerlab_ topologies in a Kubernetes cluster. The **c9s** provider creates a _containerlab_ topology file and deploys it with the _containerlab_ **c9s** runtime; you need _containerlab_ and access to a Kubernetes cluster running _clabernetes_, but you don't need root privileges or a container runtime for the lab nodes on the host running _netlab_.

:::{admonition} AI-Generated Content
:class: note

The draft of this documentation was written by AI.
:::

```{warning}
The **c9s** provider is a work in progress. It can create, start, stop, and configure a lab, display its status, and run commands in the lab nodes with **netlab connect** and **netlab exec**. The Ansible-based commands (**netlab config**, **netlab validate**, and **netlab collect**) are not supported.
```

```eval_rst
.. contents:: Table of Contents
   :depth: 2
   :local:
   :backlinks: none
```

## Requirements

To use the **c9s** provider, you need:

* _containerlab_ 0.84.0 or later, or a build of its main branch with the **exec --stdin** and **--tty** options (srl-labs/containerlab#3614). The **c9s** provider checks the version number that `containerlab version` reports, and a main build reports a version such as `0.84.0-main.<commit>`, so the check cannot tell a main build from before that change apart from one after it. Use a main build from 2026-11-26 or later.
* A Kubernetes cluster running _clabernetes_ release 0.11.0 or later (required by _containerlab_ 0.83.0). _containerlab_ stores the node data in persistent volumes (the cluster needs a default storage class) and exposes the node ports with LoadBalancer services.
* The **CLAB_KUBECONFIG** or **KUBECONFIG** environment variable pointing to the kubeconfig file of that cluster. Set the **CLAB_KUBE_CONTEXT** environment variable to use a context other than the current context of the kubeconfig file.

Use `provider: c9s` in the lab topology to select the **c9s** provider.

## Using the c9s Provider

The **c9s** provider [inherits the containerlab device settings](dev-devices-provider-inheritance) and uses the same [container images](clab-images). You can change the device settings for the **c9s** provider in the **defaults.devices._device_.c9s** dictionary, for example:

```
defaults.devices.frr.c9s.image: registry.example.com/frr:10.7.1
```

## Configuring and Accessing the Lab Nodes

**netlab up** configures the lab nodes like the other providers do (use **netlab up --no-config** to skip the configuration). Linux and FRR containers get their configuration from the **sh** and **cp_sh** configuration scripts: the **sh** scripts are mapped into the containers and executed there, and the **cp_sh** scripts are copied into the containers with the same _containerlab_ exec command.

**netlab connect** and **netlab exec** run commands in the lab nodes with the _containerlab_ **exec** command of the **c9s** runtime. The output of the command is printed. _containerlab_ returns the return code of the command, but the **netlab connect** and **netlab exec** commands exit with status 0 whatever the command returned (the _netlab_ command line does not pass the status on, for every provider). **netlab connect** without a command starts an interactive shell in the node, attached to the terminal:

```
netlab connect h1 ip -br addr show
netlab exec h1 ping -c 3 10.1.0.2
netlab connect h1
netlab connect r1 vtysh
```

In a terminal, **netlab connect** (with or without a command) and **netlab exec** give the command the terminal and its input, so interactive programs such as **vtysh** work, and the command ends with the remote process. A command that runs without a terminal (for example, in a script) gets no input (its stdin is `/dev/null`), so an open input pipe does not keep it waiting.

**netlab up** deploys the lab into the `c9s-`_lab_ Kubernetes namespace. The names of the lab nodes are _lab_-_node_; the _containerlab_ **c9s** runtime changes the lab and node names into Kubernetes names (for example, `R_1` becomes `r-1`). **netlab down** removes the lab, including the persistent volumes of the lab nodes.

The lab name (the topology **name**, by default the name of the lab directory) has to be unique within the Kubernetes cluster. **netlab up** removes an existing lab with the same name, for example, a lab another user started from a directory with the same name.

You can use the node parameters described in [](clab-other-parameters) in the **c9s** node dictionary (for example, **c9s.env**), apart from **stages**, **start_after**, **network-mode**, and **runtime**. The **c9s.restart-policy** parameter can be `always` (default for Linux containers) or `unless-stopped`.

(c9s-ssh-devices)=
## SSH-Managed Devices

Devices that _netlab_ configures over SSH, for example **cat8000v**, listen on the SSH port of their node. By default _netlab_ uses the management IP address of the node to reach them for the Ansible inventory, netmiko connections, and the SSH readiness check. That address is not reachable from inside the Kubernetes cluster, so when you run _netlab_ inside the cluster, set the **c9s** provider setting **ssh_service_names** to `true`:

```
defaults.providers.c9s.ssh_service_names: true
```

With this setting, _netlab_ reaches each node that does not use the docker connection (in practice, the SSH-managed devices) with the name of the Kubernetes Service that _clabernetes_ creates for it, `<node>.c9s-<lab>.svc.cluster.local` (the node and lab names in Kubernetes form), and the Ansible and netmiko configuration of these devices runs as usual. The name assumes the cluster domain is `cluster.local`, the Kubernetes default; a cluster with another domain needs that domain in place of `cluster.local`, which this release does not configure. The device configurations still use the management IP address. Without the setting, _netlab_ tries the management IP address, which the cluster cannot reach, so the netmiko configuration of an SSH-managed device fails with a connection error, and the configuration modes that the **c9s** provider cannot deploy fail with an error that names this setting.

(c9s-limitations)=
## Limitations

_clabernetes_ cannot implement all _containerlab_ features, and the **c9s** provider does not support all _netlab_ features yet:

* You can use only point-to-point links between managed nodes. The **c9s** provider rejects [multi-access links and stub links](links-types) unless you [turn the stub links into loopbacks](links-loopback). It also rejects links with [unmanaged nodes](external-unmanaged); _containerlab_ would turn them into stub links.
* The _containerlab_ **c9s** runtime changes the node names into Kubernetes names (lowercase, with a dash instead of every run of other characters than letters, digits, and dashes, and without leading or trailing dashes); the node names have to be unique after that change.
* _clabernetes_ release 0.12.1 and older cannot deploy a node that belongs to more than one [group](topo-groups), and _netlab_ adds every Linux node to two groups. The _containerlab_ topology lists all groups of a node, and _clabernetes_ uses that list as a Kubernetes label value, which cannot contain commas.
* _clabernetes_ ignores the [management network](clab-mgmt-ip) settings. The lab nodes get the management IP addresses assigned by _netlab_, but you cannot reach them from the host running _netlab_ (**netlab status** displays them anyway).
* You cannot use [uplinks](clab-network-external) or [port forwarding](clab-port-forwarding). _clabernetes_ exposes a set of default ports and the container ports listed in **c9s.ports** on the LoadBalancer address of each lab node.
* You cannot combine the **c9s** provider with [other virtualization providers](labs-multi-provider), or use the _containerlab_ [stages or batches](clab-batches).
* The **c9s** provider cannot execute configuration scripts within the container network namespace on the host (the **ns** configuration mode). Linux containers execute their configuration scripts within the containers. The BusyBox **ip** command in the default Linux container image ignores the bond parameters; use an image with the **iproute2** package to configure [link aggregation](module-lag) on Linux containers.
* The **c9s** provider does not map the `/etc/hosts`, `/etc/hostname`, and `/etc/resolv.conf` files into the containers (_clabernetes_ manages them), and rejects the **c9s.binds** that map other files into them.
* The **c9s** provider deploys only the **sh** and **cp_sh** configuration scripts (and the startup configuration) in the containers. A container node whose configuration needs another mode, for example Ansible, fails with an error when its configuration is deployed. SSH-managed devices are configured by the Ansible and netmiko runs of _netlab_ when **ssh_service_names** is set (see [](c9s-ssh-devices)).
* The **c9s** provider does not support [traffic control](links-netem), **netlab config**, **netlab validate**, **netlab collect**, **netlab capture**, or **netlab node** yet.
* The configuration templates of some devices use the _containerlab_ node data (for example, **clab.type**). **netlab create** fails for Nokia SR OS nodes (**sros** and **srsim** devices) with the **c9s** provider.
