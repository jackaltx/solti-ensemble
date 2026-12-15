# postgresql

PostgreSQL from the distribution packages (Debian/Ubuntu), listening on localhost only, with a list
of users and databases. Generic: callers pass their own users and databases.

```yaml
- hosts: db_hosts
  roles:
    - role: jackaltx.solti_ensemble.postgresql
      vars:
        postgresql_users:
          - { name: synapse, password: "{{ synapse_db_password }}" }
        postgresql_databases:
          - { name: synapse, owner: synapse, encoding: UTF8, lc_collate: C, lc_ctype: C, template: template0 }
```

| Variable | Default | Purpose |
| --- | --- | --- |
| `postgresql_state` | `present` | `absent` stops and removes the packages |
| `postgresql_users` | `[]` | `name`, `password` (from your secret store) |
| `postgresql_databases` | `[]` | `name`, `owner`, `encoding` (UTF8), `lc_collate`, `lc_ctype`, `template` |
| `postgresql_remove_data` | `false` | with `absent`: purge and delete `/var/lib/postgresql` |
| `postgresql_no_log` | `mylab_nolog` or `true` | hide passwords in output |

`tasks/verify.yml`: service running, each database's encoding and collation as requested, and each
owner with a password logs in over 127.0.0.1.

Needs the `community.postgresql` collection on the controller; the role installs `python3-psycopg2`
and `acl` on the host.
