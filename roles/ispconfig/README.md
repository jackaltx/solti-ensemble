# ispconfig

Installs ISPConfig 3 with its official auto-installer (`ispconfig.ai.php`, from
`ispconfig.org/downloads/ispconfig-ai.tar.gz`) and verifies it. Debian/Ubuntu.

- **Installs once.** The installer refuses to run on a server that has ISPConfig, so the role
  checks for `/usr/local/ispconfig/server/lib/config.inc.php` and a rerun changes nothing.
- **No version pin.** The installer installs the newest release of its channel (`--channel=stable`).
  `verify.yml` checks the major version (`ispconfig_verify_version_prefix`).
- **Passwords.** The installer generates the panel admin and MariaDB root passwords and writes them
  into its log. The role reads them into `ispconfig_generated` (`admin_password`,
  `mysql_root_password`), only on the run that installs, and blanks them in the log. Keeping them
  (a secrets file, Vault) is the caller's job.
- **Options** are `ispconfig_installer_args` (see `defaults/main.yml`); the installer's `--help`
  lists them all. SSH hardening and unattended upgrades belong to other roles.

```yaml
- ansible.builtin.include_role:
    name: jackaltx.solti_ensemble.ispconfig
- ansible.builtin.include_role:
    name: jackaltx.solti_ensemble.ispconfig
    tasks_from: verify
```

Used by solti-builder's `ispconfig-server` recipe (step 03).
