# ispconfig_api

Drive an ISPConfig 3 server through its remote API (JSON, `remote_api_version` 2) from Ansible.
Every task file is called on its own with `tasks_from`; there is no `main`.

| Task file | Runs | Does |
|---|---|---|
| `remote_user` | on the server (become) | turns the API on (`ispconfig_api_allowed`), creates or updates the API user in ISPConfig's database |
| `login` / `logout` | controller | opens / closes a session (`ispconfig_api_session`, 30 minutes) |
| `call` | controller | one API call: `ispconfig_api_method`, `ispconfig_api_args` → `ispconfig_api_result` |
| `wait` | controller | waits until ISPConfig's job queue is empty (the server has applied every change) |
| `form_defaults` | on the server | the panel's form defaults → `ispconfig_api_form_defaults` |
| `seed` | both | applies a seed by name: adds what is missing, never changes what exists, fails on a difference |

## Why it looks like this

ISPConfig's remote API has a few habits that decide the design (measured 2026-12-24 on 3.4.1):

- **It ships off.** `security_settings.ini` has `remote_api_allowed=no`. Out-of-box stays unless
  the instance sets `ispconfig_api_allowed: true`.
- **No API call makes an API user.** The panel (System > Remote Users) writes a row in
  `remote_user`; `remote_user.yml` writes the same row with ISPConfig's own `crypt_password`
  (a small PHP helper, `files/api_helper.php`, piped to `php` over stdin: nothing is left on disk).
- **An empty address list lets every address in.** The role always writes the list and refuses
  an empty one unless `ispconfig_api_allow_any_address: true`.
- **The API doesn't fill fields the way the panel does.** It takes the form's defaults only for
  checkboxes and server fields; a count left out is 0 (the panel: -1, unlimited). So `seed` sends
  the panel's form defaults first (read on the server, empty ones left out), then
  `ispconfig_api_corrections` (form defaults the form itself refuses: each one commented), then
  the seed's values. Server fields are left to the API, which picks a server only when it runs
  that service.
- **Objects are linked by integer IDs.** A seed uses names; `seed` looks each object up by name,
  adds it if missing and keeps the ID ISPConfig gave it, so the next object can point at it
  (site → client, database → site + database user).
- **Changes are queued.** The panel and the API write a job queue; ISPConfig's cron job
  (`server.sh`, every minute) applies it. Check results after `wait`.
- **Client logins aren't supported by the API**, and wrong API passwords never reach `auth.log`
  (fail2ban can't see them; ISPConfig limits 10 tries in 5 minutes per address).

## Use

```yaml
- name: API user (on the ISPConfig server)
  ansible.builtin.include_role:
    name: jackaltx.solti_ensemble.ispconfig_api
    tasks_from: remote_user
  vars:
    ispconfig_api_allowed: true
    ispconfig_api_password: "{{ my_api_password }}"
    ispconfig_api_remote_ips: ["192.0.2.10"]

- name: Seed
  block:
    - ansible.builtin.include_role: {name: jackaltx.solti_ensemble.ispconfig_api, tasks_from: login}
    - ansible.builtin.include_role: {name: jackaltx.solti_ensemble.ispconfig_api, tasks_from: seed}
      vars:
        ispconfig_api_seed: "{{ my_seed }}"
        ispconfig_api_seed_passwords: {"client:jdoe": "...", "mailbox:me@example.org": "...", "dbuser:c1db": "..."}
    - ansible.builtin.include_role: {name: jackaltx.solti_ensemble.ispconfig_api, tasks_from: wait}
  always:
    - ansible.builtin.include_role: {name: jackaltx.solti_ensemble.ispconfig_api, tasks_from: logout}
```

A seed (YAML) has `seed:` (its name), `clients`, `websites`, `mail_domains`, `mailboxes`,
`databases` and `dns_zones` (with `records`: A, AAAA, CNAME, MX, NS, TXT; see `tasks/seed_zone.yml`);
each item may carry `extra:` (raw API parameters). Mail forwards, FTP and shell users and cron jobs
are not supported yet (the role refuses a seed that has them). A zone gets the panel's defaults,
DNSSEC included (`dnssec: false` to turn it off); each record added raises the zone's serial.
A website's `php_version` names an entry of System > Additional PHP Versions (`"PHP 8.2"`): the
role looks its ID up (`server_get_php_versions`) and pins the site to it, so the site keeps that
PHP when the system PHP changes; a name the server doesn't offer fails the run. Left out, the site
gets the server's default PHP (`server_php_id` 0), which follows the system PHP. The panel picks
the named entry; the API's form default is 0 (solti-builder ledger O28).
A website's `stats_type` (`awstats`, `goaccess`, `webalizer`, or `""` for None) defaults to
`ispconfig_api_stats_type` (`awstats`, the panel's default); with None ISPConfig writes no
statistics for the site (ledger O38).
Example: solti-builder's ispconfig-server recipe, step 07.

## Variables

See `defaults/main.yml`. The password is the caller's (`ispconfig_api_password`); tasks with
secrets use `no_log: "{{ ispconfig_api_no_log }}"` (default `mylab_nolog`, true).
