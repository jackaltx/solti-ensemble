# Wireguard Role

## Overview
An Ansible role for managing Wireguard VPN client installation and configuration on Rocky Linux 9 and Debian 12 systems.

The role has two modes. The original **client mode** (`main.yml`: one client to one hub, from
variables) is unchanged. The **manager** (below) runs servers and clients from a database.

## Manager: servers and clients from a database

The controller keeps a SQLite database (`files/wgdb.py`): the interfaces each host runs (several
per host; an interface can be off), their peers (hosts, sites with networks behind them, road
peers), and public keys. Private and preshared keys live in Vault (KV v2), at
`<wireguard_vault_prefix>/<host>/<iface>` and `.../<iface>/peers/<peer>`, and are never printed.

```bash
W="python3 -I roles/wireguard/files/wgdb.py --db wg.sqlite"
$W init
$W iface add srv wg0 --address 10.10.0.1/24 --port 51820 --endpoint srv.example.org:51820
$W iface add srv wg1 --address 10.10.100.1/24 --port 51821 --endpoint srv.example.org:51821 --disabled
$W peer add srv wg0 laptop --client-host laptop          # we manage the laptop's end too
$W peer add srv wg1 office --kind site --allowed 192.0.2.0/24 --public-key <its key>
$W list
ansible-playbook jackaltx.solti_ensemble.wireguard_manager -e wireguard_db=$PWD/wg.sqlite
```

| Task file | Runs on | Does |
|---|---|---|
| `install.yml` | hosts | `wireguard-tools` on Debian and RHEL (`wireguard_package_state: latest` to update); `/etc/wireguard` 0700 |
| `manage.yml` | controller | `wgdb.py keys`: makes missing keys in Vault, rotates `wireguard_rotate`, prunes keys the database no longer has (`wireguard_prune`), records public keys; writes the text dump `wg.sql` |
| `apply.yml` | hosts | each interface the database gives the host (server or client end), 0600; a running interface gets `wg syncconf` (no drop) unless its shape changed (address, port, routes, PostUp profile), then a restart; an interface that is off is stopped and disabled; a managed config the database dropped is stopped and removed |
| `mesh_verify.yml` | hosts | each interface on: up, running peers = the database's, a fresh handshake and a ping for every peer whose end is in the play; each interface off: no link |

Rotating: `-e '{"wireguard_rotate": ["srv/wg0/laptop"]}'` (one peer: new key pair and preshared
key, both ends updated). `srv/wg0` rotates the server's own key, which every client of that
interface must follow in the same run. Optional NAT for an interface: `wgdb.py iface set ... --postup
nat --nat-out eth0` (MASQUERADE + FORWARD; off by default; not yet tested).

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
