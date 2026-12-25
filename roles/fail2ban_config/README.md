# Fail2Ban with Git Configuration Versioning

## Overview

This Ansible role manages Fail2Ban with an integrated Git-based configuration tracking system, allowing for complete version control of all changes to your Fail2Ban setup. It provides a reliable way to track configuration changes over time, with the ability to easily roll back to prior working configurations.

## Features

- Installation and configuration of Fail2Ban
- Git-based configuration versioning for comprehensive change tracking
- Automatic commits of configuration changes with timestamps
- Customizable jails and filters
- AbuseIPDB reporting integration
- Consistent configuration across multiple servers

## Key Benefits of Git-Based Configuration Versioning

1. **Complete Audit Trail**: Every configuration change is recorded with timestamps and commit messages
2. **Simplified Rollbacks**: Quickly revert to previous configurations when needed
3. **Compliance Support**: Provides documentation of security control changes for compliance requirements
4. **Troubleshooting**: Easily identify what changed and when if issues arise
5. **Centralized Management**: Maintain a single source of truth for all fail2ban configurations

## Usage Examples

### Basic Installation with Git Versioning

```yaml
- hosts: webservers
  roles:
    - role: jackaltx.solti_monitoring.fail2ban
      vars:
        fail2ban_state: present
        fail2ban_git_versioning:
          enabled: yes
          repository_path: "/var/lib/fail2ban/git"
          commit_msg: "Configuration updated by Ansible on {{ ansible_date_time.iso8601 }}"
```

### Advanced Configuration

```yaml
- hosts: webservers
  roles:
    - role: jackaltx.solti_monitoring.fail2ban
      vars:
        fail2ban_state: configure
        fail2ban_jail_defaults:
          bantime: 1h
          findtime: 10m
          maxretry: 5
        fail2ban_jails:
          - name: apache-auth
            enabled: true
            port: http,https
            filter: apache-auth
            logpath: /var/log/apache2/error.log
            maxretry: 3
            findtime: 30m
            bantime: 2h
          - name: wordpress-hard
            enabled: true
            filter: wordpress-hard
            logpath: /var/log/auth.log
            maxretry: 1
            port: http,https,8080,8081
            action: 
              - %(action_)s
              - "%(action_abuseipdb)s[abuseipdb_category=\"21,15\"]"
```

## Viewing Configuration History

After deployment, you can view the configuration history on a server:

```bash
cd /var/lib/fail2ban/git
git log --oneline
git show <commit-hash>
```

To revert to a previous configuration:

```bash
cd /var/lib/fail2ban/git
git checkout <commit-hash> -- .
cp -r * /etc/fail2ban/
systemctl restart fail2ban
git commit -m "Reverted to previous configuration"
```

## Extending to Other Monitoring Tools

This git-based versioning approach can be extended to other monitoring tools using a similar pattern:

1. Create a git repository directory for each tool
2. Commit the current configuration before making changes
3. Apply configuration changes
4. Commit the new configuration with a descriptive message
5. Restart the service if needed

Examples of other tools that could benefit from this approach:

- Telegraf
- Logrotate
- UFW Firewall rules
- ModSecurity rules

## Role Variables

### Logging and backends (two different settings)

Two settings were mixed up before 2026-12-23. They do different things:

- **`fail2ban_config.logtarget`**: where fail2ban writes **its own** log (bans, unbans).
  Default `SYSTEMD-JOURNAL`, so Grafana Alloy/Loki get the bans without reading a file. This is
  the "journald integration".
- **`fail2ban_jail_defaults.backend`**: how **jails read the logs they watch**. Default `auto`:
  a jail with a `logpath` reads its files. A global `systemd` makes every jail read the journal
  and ignore its `logpath`, so the apache, mail and ispconfig-auth jails see nothing (Apache,
  dovecot via rsyslog and ISPConfig write files). Journal jails set it themselves: `sshd`
  (`sshd_backend = systemd`) and `recidive`.

**recidive and the journal.** With `logtarget = SYSTEMD-JOURNAL`, recidive uses the
`recidive-journal` filter with `backend = systemd`. In the journal a ban reads `[jail] Ban <ip>`
at priority 4, with no `NOTICE`, so the stock recidive filter (which needs `NOTICE` and
`journalmatch PRIORITY=5`) matches nothing.

Loki query for bans:

```logql
{service_type="fail2ban"}
| regexp `\[(?P<jail>[^\]]+)\]\s+(?P<action>Ban|Unban)\s+(?P<banned_ip>\d+\.\d+\.\d+\.\d+)`
```

See [solti-monitoring/roles/alloy/README.md](../../solti-monitoring/roles/alloy/README.md) for detailed Loki query examples.

### Per-host settings (2026-12-23)

```yaml
fail2ban_abuseipdb_enabled: false    # on requires fail2ban_abuseipdb_api (the role fails without it)
fail2ban_abuseipdb_api: ""           # per host: inventory (ansible-vault), Vault or a secrets file
fail2ban_ignoreip_extra: []          # operator hosts never banned
fail2ban_watch_default_vhost: true   # apache jails also watch /var/log/apache2/{access,error}.log
fail2ban_ispconfig_api_jail: false   # ispconfig profile: ban (1 hit, 1 week) a RIGHT API password used
                                     #   from an address not on the API user's list (a leaked password;
                                     #   ISPConfig logs wrong API passwords nowhere). For an API that is on
fail2ban_enable_groups: []           # e.g. [matrix], [ftp], [wordpress] on top of the profile
fail2ban_disable_groups: []
fail2ban_matrix_logpath: /var/log/ispconfig/httpd/matrix.jackaltx.com/access.log
fail2ban_verify_jails: []            # verify.yml: these jails must run
```

The `ispconfig` profile runs `base` (sshd, recidive) and `ispconfig` (ispconfig-auth, the apache
set, dovecot, postfix-comprehensive). `ftp`, `wordpress` and `matrix` are off unless switched on.

### Verify

`tasks_from: verify` runs `verify_0_install.yml` (config test, service, log target) and
`verify_1_jails.yml` (expected jails running; no blind jail: every jail has a file or journal
matches). Read-only; works under `--check`.

### Other Key Variables

```yaml
# Main configuration
fail2ban_state: present              # Options: present, configure, absent
fail2ban_jail_profile: "default"     # Options: default, ispconfig

# Jail defaults
fail2ban_jail_defaults:
  ignoreip: 127.0.0.1/8 ::1
  bantime: 60m
  findtime: 30m
  maxretry: 3
  backend: auto                      # how jails read their logs (see above)

# Git versioning
fail2ban_git_versioning:
  enabled: yes
  repository_path: "/opt/solti-repo/fail2ban"
  manage_repository: yes
```

See [defaults/main.yml](defaults/main.yml) for complete variable reference.
