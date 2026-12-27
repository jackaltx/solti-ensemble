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
  lists them all. FTP (pure-ftpd) is installed, as the installer does by default. SSH hardening and unattended upgrades belong to other roles.

```yaml
- ansible.builtin.include_role:
    name: jackaltx.solti_ensemble.ispconfig
- ansible.builtin.include_role:
    name: jackaltx.solti_ensemble.ispconfig
    tasks_from: verify
```

## Certificates (`tasks_from: certificates`)

Installs the server and mail certificates where a hand-tuned ISPConfig server keeps them
(fleur's acme.sh layout), and reloads only what changed:

| Certificate | Files | Served by |
|---|---|---|
| server | `ispserver.crt` (full chain, 0644), `ispserver.key` (0600), `ispserver.pem` (key + chain, 0600) | panel 8080, apps 8081, the default TLS site, pure-ftpd (`.pem`) |
| mail | `/etc/postfix/smtpd.cert` (0644), `smtpd.key` (0600), **files**, not the installer's links | Postfix, dovecot (`ssl_cert = </etc/postfix/smtpd.cert`) |

- Owner `root:root`: Postfix and dovecot read keys as root.
- **Before writing** it refuses a certificate whose key doesn't match, that doesn't cover
  `ispconfig_cert_names`, or that expires within `ispconfig_cert_min_days` (21).
- **After an ISPConfig update** run it again: the update puts back the links
  `smtpd.cert -> ispserver.crt`, and this replaces them (tested by putting the links back).
- **443:** `ispconfig_default_tls_site: true` adds `000-solti-default-ssl.conf`, a `*:443` twin of
  the default site with the server certificate, named `default.invalid` so it never hides a real
  site's own TLS vhost. A fresh install has no TLS site on 443 and answers plain HTTP there. Off
  by default; turning it off removes the file.

```yaml
- ansible.builtin.include_role:
    name: jackaltx.solti_ensemble.ispconfig
    tasks_from: certificates
  vars:
    ispconfig_cert_fullchain: "{{ server_fullchain_pem }}"     # server certificate first
    ispconfig_cert_key: "{{ server_key_pem }}"
    ispconfig_cert_names: [server.example.org]
    # ispconfig_mail_cert_fullchain / _key: default to the server certificate
    ispconfig_default_tls_site: true
```

The facts `ispconfig_certs.server` / `.mail` (fingerprint, names, enddate) are set for checks.

## FTP (`tasks_from: ftp`)

pure-ftpd as the installer sets it, unless an instance asks for more. Rerun it after an ISPConfig
update.

| Variable | Default (installer) | Hardened |
|---|---|---|
| `ispconfig_ftp_tls` | `1`: TLS optional, cleartext logins accepted | `2` logins only over TLS; `3` logins and data over TLS (pure-ftpd's README calls it "extreme") |
| `ispconfig_ftp_passive_ports` | `""`: any port | e.g. `"40110 40210"`, a range a firewall can allow |
| `ispconfig_ftp_disable_inetd` | `false` | `true`: stop and disable the `openbsd-inetd` the FTP package pulls in (pure-ftpd runs standalone) |

pure-ftpd restarts only when a setting changed. Its certificate is `ispserver.pem` (see
Certificates). Chroot (`ChrootEveryone yes`) and no anonymous logins are the installer's.

## Antivirus action (`tasks_from: antivirus`)

As installed, rspamd does nothing with a virus ClamAV finds: `local.d/antivirus.conf` leaves
`action` commented out and `CLAM_VIRUS` has no score, so the message is delivered unless other
symbols score. The instance can ask for more; the rules go in `local.d/force_actions.conf`, a
file ISPConfig doesn't ship (an `override.d/antivirus.conf` would replace the installer's whole
`clamav` block, servers included).

| Variable | Default (installer) | Hardened |
|---|---|---|
| `ispconfig_virus_action` | `none` | `reject`: refused in the SMTP session (554), never stored; EICAR counts as a virus |
| `ispconfig_virus_scan_fail_softreject` | `false` | `true`: a failed scan (clamd down or reloading) gets a 4xx, the sender retries |

rspamd reloads only when the file changed; the check reads the merged config back.

## Mail protocols (`tasks_from: mail_protocols`)

As installed, Dovecot serves `imap pop3 lmtp sieve`: POP3 on 110/995 and ManageSieve on 4190, on
every address. The panel turns POP3 off only per mailbox.

| Variable | Default (installer) | Hardened |
|---|---|---|
| `ispconfig_dovecot_pop3` | `true` | `false`: IMAP only, 110/995 closed |
| `ispconfig_managesieve` | `public` | `localhost` (127.0.0.1:4190, for webmail) or `off` |

ISPConfig rewrites `dovecot.conf` on an update, so the settings go where ISPConfig itself keeps
custom Dovecot settings: `conf.d/99-ispconfig-custom-config.conf` (included last by its template)
and `server/conf-custom/install/dovecot_custom.conf.master`, which the installer and updater copy
to that file. With the defaults neither file exists. Delivery and ISPConfig's Sieve filters run at
LMTP and are not affected. Dovecot restarts only when the file changed.

## memcached (`tasks_from: memcached`)

`ispconfig_memcached: true` (installer: installed and running). Nothing in ISPConfig, Roundcube or
rspamd uses it; `false` stops and disables it. The package and PHP's `memcache` extension stay.
Turn off Telegraf's memcached input with it.

## PHP extensions (`tasks_from: php_extensions`)

ISPConfig 3.4's installer adds `apcu`, `enchant`, `imagick` and `memcache` to the system PHP.
Neither ISPConfig nor Roundcube needs them (Roundcube only recommends `enchant`, for one
spell-check engine). `ispconfig_php_disabled_extensions` (default `[]`) lists the ones to turn off
with `phpdismod` for every SAPI; the packages stay, so `phpenmod` brings one back. PHP-FPM restarts
only when something changed; the check reads `php -m` and `php-fpm -m`.

Used by solti-builder's `ispconfig-server` recipe (steps 03 and 04).
