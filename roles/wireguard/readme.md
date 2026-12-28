# Wireguard Role

## Overview
An Ansible role for managing Wireguard VPN client installation and configuration on Rocky Linux 9 and Debian 12 systems.

The role has two modes. The original **client mode** (`main.yml`: one client to one hub, from
variables) is unchanged. The **manager** (below) runs servers and clients from a database.

## Manager: servers and clients from inventory

The layout is inventory. Each server host lists the interfaces it runs (`wireguard_interfaces`:
several per host; an interface can be off) and their peers: hosts, sites with networks behind
them, road peers. A config is made only where the layout asks for one. A peer with `host:` is an
inventory host whose end we manage: its client config is derived from the peer entry, so the
client host needs no vars of its own. Keys live in Vault (KV v2), never in inventory:
`<wireguard_vault_prefix>/<host>/<iface>` (the server's private key) and
`.../<iface>/peers/<peer>` (the preshared key, plus the peer's private key when we hold its end).
Every key write is a new Vault version, so Vault's metadata is the key history.

```yaml
# host_vars of srv (or an inventory file)
wireguard_interfaces:
  - name: wg0
    address: 10.10.0.1/24
    port: 51820
    endpoint: srv.example.org:51820
    peers:
      - {name: laptop, address: 10.10.0.2, host: laptop}       # we manage the laptop's end
      - {name: phone, address: 10.10.0.3, kind: road}          # no public_key: its key pair is made, in Vault
  - name: wg1
    address: 10.10.100.1/24
    port: 51821
    endpoint: srv.example.org:51821
    enabled: false
    peers:
      - {name: office, address: 10.10.100.2, kind: site, allowed: [192.0.2.0/24], public_key: "<its key>"}
```

```bash
ansible-playbook jackaltx.solti_ensemble.wireguard_manager -i <inventory> -e wireguard_hosts=srv,laptop
```

Interface keys: `name`, `address` (with the tunnel's prefix), `port`, `endpoint`, `enabled`
(default true), `postup` (`none` | `nat`, with `nat_out`), `psk` (`per_peer`, the default: each
peer its own preshared key | `shared`: one for the interface, at `.../<iface>/psk`). Peer keys: `name`, `address` (no prefix,
inside the interface's network), `kind` (`host` | `site` | `road`), `allowed` (networks behind the
peer), `host` (we manage its end) with `client_iface` (default `wg0`) and `routes` (default the
interface's network), or `public_key` (we don't manage its end), `keepalive` (25), `enabled`,
`psk` (`own` | `shared` | `none`; default from the interface's `psk`).

`managed_client` (default: true when no `public_key` is given):

| | `managed_client: true` | `managed_client: false` (an independent end: a UniFi gateway, a phone) |
|---|---|---|
| private key | made here, in Vault | the device's; `public_key` required |
| its own preshared key | made here | set in Vault by the operator (the device's value); missing → the run stops, naming the path |
| a shared preshared key it uses | made here when missing | set by the operator; missing → the run stops |
| `host:` | optional: with it, Ansible writes the client end; without it, the end is installed by hand from Vault (the run notes it) | not allowed |

A rotation that breaks an end without `host:` (the peer itself, a shared preshared key it uses,
or the server's own key) is refused unless `-e wireguard_rotate_force=true`; the run then lists
the ends to update by hand.
Unknown keys, a peer address outside the network or used twice, an unknown `host` and two
interfaces of the same name on one host fail the run before anything changes.

| Task file | Runs on | Does |
|---|---|---|
| `install.yml` | hosts | `wireguard-tools` on Debian and RHEL (`wireguard_package_state: latest` to update); `/etc/wireguard` 0700 |
| `manage.yml` | controller | collects every host's `wireguard_interfaces`; `files/wgmesh.py` checks the layout, makes missing keys in Vault, rotates `wireguard_rotate`, prunes keys the layout dropped (`wireguard_prune`, under the play's hosts only), and returns the layout with public keys (`wireguard_layout`) |
| `apply.yml` | hosts | each interface the layout gives the host (server or client end), 0600; a running interface gets `wg syncconf` (no drop) unless its shape changed (address, port, routes, PostUp profile), then a restart; an interface that is off is stopped and disabled; a managed config the layout dropped is stopped and removed |
| `import.yml` | hosts, then controller | once, before the manager takes over a hand-made tunnel: reads the existing configs read-only (server interfaces, and the client ends of peers with `host:`), matches peers to the layout by tunnel address, and writes the server key, preshared keys and managed ends' keys to Vault. Every check runs first; nothing is written if any fails (a key that doesn't match, preshared keys that differ between ends or within a shared group, a managed peer without `host:` whose key isn't in Vault, a different value already in Vault without `wireguard_import_overwrite`). Playbook `jackaltx.solti_ensemble.wireguard_import`; then the manager with `--check` should create no keys |
| `mesh_verify.yml` | hosts | each interface on: up, running peers = the layout's, a fresh handshake (`wg show`) for every peer whose end is in the play, pings reported (`no_pong=`; failing only with `wireguard_mesh_ping_required`); each interface off: no link |

Rotating: `-e '{"wireguard_rotate": ["srv/wg0/laptop"]}'` (one peer: new key pair and preshared
key, both ends updated in the run). For a peer we don't manage (a phone, a UDR), the new preshared
key must be pasted into the device from Vault. `srv/wg0` rotates the server's own key, which every
client of that interface must follow. `srv/wg0:psk` rotates the interface's shared preshared
key, which every peer sharing it must follow. Per-peer is the default because a leak or a rotation
then touches one pair only. Optional NAT for an interface: `postup: nat` with
`nat_out: eth0` (MASQUERADE + FORWARD; off by default; not yet tested).

Removing a peer from the layout removes its Vault keys and, when its host is in the play, its
client config. A host dropped from the inventory altogether keeps its Vault keys (prune only looks
under the play's hosts).

Tested (level 2) by solti-builder's `recipes/ispconfig-server/tests/wireguard.yml`: two servers on
one host, a client, rotate, remove, re-add, an interface on and off, rerun `changed=0`, `--check`.

## Features
- Automated installation and configuration of Wireguard client
- Cross-platform support (Rocky 9 and Debian 12)
- Secure key generation and management
- Automatic key backup to local data directory
- Idempotent installation and removal
- Configurable client settings

## Requirements
- Ansible 2.9 or higher
- Root or sudo access on target systems
- Python 3.6 or higher

## Role Variables

### Required Variables
```yaml
wireguard_svr_public_key: ""        # Server's public key
wireguard_cluster_preshared_key: "" # Pre-shared key for the VPN
wireguard_server_endpoint: ""       # Server's public IP or hostname
```

### Optional Variables
```yaml
wireguard_state: present            # Role state (present/absent)
wireguard_client_ip: "10.10.0.2/24" # Client IP address
wireguard_server_port: "51820"      # Server port
wireguard_server_allowed_ips: "10.10.0.1/24" # Allowed IP range
```

## States

### Present State
When `wireguard_state: present`, the role will:
1. Validate required variables
2. Install Wireguard packages
3. Generate client keys if not present
4. Back up keys to ./data directory
5. Configure wg0.conf
6. Set appropriate permissions

### Absent State
When `wireguard_state: absent`, the role will:
1. Stop Wireguard service
2. Remove all Wireguard configurations
3. Uninstall Wireguard packages
4. Remove backed-up keys

## Tags

The role uses the following tags for granular execution control:

### Primary Tags
- `wireguard`: All Wireguard-related tasks
- `wireguard:config`: Configuration tasks
- `wireguard:install`: Installation tasks
- `wireguard:remove`: Removal tasks
- `wireguard:validate`: Variable validation tasks
- `wireguard:packages`: Package management tasks
- `wireguard:keys`: Key management tasks
- `wireguard:service`: Service management tasks

## Usage Examples

### Basic Installation
```yaml
- hosts: vpn_clients
  roles:
    - role: wireguard
      vars:
        wireguard_svr_public_key: "AbCdEf123..."
        wireguard_cluster_preshared_key: "XyZ789..."
        wireguard_server_endpoint: "vpn.example.com"
  tags:
    - wireguard
```

### Configuration Only
```yaml
- hosts: vpn_clients
  roles:
    - role: wireguard
      vars:
        wireguard_svr_public_key: "AbCdEf123..."
        wireguard_cluster_preshared_key: "XyZ789..."
        wireguard_server_endpoint: "vpn.example.com"
  tags:
    - wireguard:config
```

### Package Installation Only
```yaml
- hosts: vpn_clients
  roles:
    - role: wireguard
  tags:
    - wireguard:packages
```

### Validate Configuration
```yaml
- hosts: vpn_clients
  roles:
    - role: wireguard
      vars:
        wireguard_svr_public_key: "AbCdEf123..."
        wireguard_cluster_preshared_key: "XyZ789..."
        wireguard_server_endpoint: "vpn.example.com"
  tags:
    - wireguard:validate
```

### Tag Usage Examples

Run only configuration tasks:
```bash
ansible-playbook playbook.yml --tags "wireguard:config"
```

Skip package installation:
```bash
ansible-playbook playbook.yml --skip-tags "wireguard:packages"
```

Run validation and configuration:
```bash
ansible-playbook playbook.yml --tags "wireguard:validate,wireguard:config"
```

## Usage Examples

### Basic Installation
```yaml
- hosts: vpn_clients
  roles:
    - role: wireguard
      vars:
        wireguard_svr_public_key: "AbCdEf123..."
        wireguard_cluster_preshared_key: "XyZ789..."
        wireguard_server_endpoint: "vpn.example.com"
```

### Custom Configuration
```yaml
- hosts: vpn_clients
  roles:
    - role: wireguard
      vars:
        wireguard_state: present
        wireguard_svr_public_key: "AbCdEf123..."
        wireguard_cluster_preshared_key: "XyZ789..."
        wireguard_server_endpoint: "vpn.example.com"
        wireguard_client_ip: "10.10.0.100/24"
        wireguard_server_port: "51821"
```

### Removal
```yaml
- hosts: vpn_clients
  roles:
    - role: wireguard
      vars:
        wireguard_state: absent
```

## Suggested Improvements

### Security Enhancements
1. Add support for hardware security modules (HSM) for key storage
2. Implement automated key rotation
3. Add support for multi-factor authentication
4. Implement certificate-based authentication option

### Functionality Improvements
1. Add support for multi-peer configurations
2. Implement bandwidth monitoring and logging
3. Add support for traffic shaping and QoS
4. Create automatic backup and restore procedures
5. Add support for IPv6

### Operational Improvements
1. Add health check monitoring
2. Implement automatic failover capability
3. Add performance metrics collection
4. Create automatic documentation generation
5. Add integration with popular monitoring systems

### Management Improvements
1. Add web interface for configuration management
2. Create API endpoints for programmatic management
3. Implement configuration validation tools
4. Add support for configuration templates
5. Create migration tools for different VPN solutions

## License
MIT

## Author Information
Created and maintained by Your Organization

---
*Documentation format follows the OpenAPI/AsyncAPI documentation style guide version 3.0, incorporating elements from the Ansible Galaxy role documentation requirements.*
