# prepare_solti_user

Makes a user account ready to run the Solti collections: Homebrew + packages, a uv-managed
Python venv, and a PATH that non-interactive SSH sessions (i.e. Ansible) can see.
Runs entirely as the user — no sudo.

Supported: **macOS (Darwin)**. Linux is the long-term goal: add `tasks/packages_<os_family>.yml`
and widen the OS assert in `tasks/main.yml`; `venv.yml` and `shell_env.yml` are already OS-neutral
(Linux will want `prepare_solti_user_shell_env_file` pointed at a bash file).

## Lifecycle

```bash
cd solti-ensemble
./manage-feature.sh -i inventory/hosts/jackbook15.yml prepare_solti_user present
./manage-feature.sh -i inventory/hosts/jackbook15.yml prepare_solti_user verify
./manage-feature.sh -i inventory/hosts/jackbook15.yml prepare_solti_user absent   # removes the shell block only
```

`present` does, in order:

1. **Darwin packages** — require Xcode CLT; install Homebrew if missing; brew formulae + casks.
2. **Shell env** — managed block in `~/.zshenv`: PATH (`~/.local/bin`, brew, `~/.orbstack/bin`)
   and `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES`. zsh reads `~/.zshenv` for every shell, including
   `ssh host cmd`, which is what makes `docker`, `brew`, `uv`, `git-crypt` work over SSH.
3. **venv** — install uv (astral installer, `~/.local/bin`), `uv python install`, `uv venv`,
   `uv pip install` the package list. Packages are unpinned; first install resolves latest.

`verify` levels: `verify_0_install` (every package present in the venv),
`verify_1_ssh_path` (tools on the non-interactive PATH, `docker compose` answers, venv imports).

## Key Variables

| Variable | Default | Purpose |
|---|---|---|
| `prepare_solti_user_venv` | `~/.venv` | venv path (`.zshrc` auto-activates it on jackbook15) |
| `prepare_solti_user_python` | `3.12` | uv-managed Python version |
| `prepare_solti_user_venv_packages` | ansible, ansible-lint, molecule, molecule-plugins, dnspython, hvac, jmespath, matrix-nio, proxmoxer, requests, docker | solti essentials |
| `prepare_solti_user_venv_packages_extra` | `[]` | per-host additions |
| `prepare_solti_user_venv_upgrade` | `false` | `true` → `uv pip install --upgrade` |
| `prepare_solti_user_brew_formulae` / `_casks` | gh, git-crypt, tree / orbstack | solti essentials |
| `prepare_solti_user_brew_formulae_extra` / `_casks_extra` | `[]` | personal apps (host vars) |
| `prepare_solti_user_shell_env_file` | `~/.zshenv` | where the PATH block goes |

## Credentials

None.

## Gotchas

- **Inventory must set `ansible_become: false`.** `manage-feature.sh` plays use `become: true`;
  on a Mac that means a sudo password prompt, and brew refuses to run as root. The host
  variable overrides the play keyword.
- **Fresh Mac:** the Homebrew installer needs sudo. Unless sudo is passwordless, the role stops
  with the one-line manual install command; run it on the Mac once, then re-run the role.
  Xcode CLT is the same: `xcode-select --install` by hand first.
- **No collection installs:** the `ansible` package already bundles `community.general`,
  `community.hashi_vault` and `community.docker`.
- **`.zshrc` is not managed.** Prompt and venv auto-activation stay hand-written; activate the venv
  *after* setting `PROMPT` so `deactivate` restores it.
- **OrbStack must be running, signed in, and the Mac awake.** The app *is* the Docker socket
  (`~/.orbstack/run/docker.sock`): quit it and `docker` fails; sign-in is needed for the personal
  license. When the Mac is idle (display asleep) the socket stops answering and `docker` hangs over
  SSH. Fine for a dev laptop — wake it first, or keep it awake for a remote run:
  `ssh jackbook15.local 'nohup caffeinate -u -t 600 >/dev/null 2>&1 &'`.
  `verify_1` uses `docker info` with a 20s timeout to catch this (`docker compose version` is client-only).
- **OrbStack privileged helper needs a one-time admin login.** Container domains
  (`http://<svc>.local`, `https://<svc>.orb.local`) are routed by OrbStack's helper, which also
  trusts its local HTTPS CA. Until it is authorized (OrbStack prompts for an admin password;
  GUI only, can't be automated over SSH), containers run and `docker ps` looks healthy but browsers
  can't reach them. Also needs Settings → "Allow access to container domains" on.
- **Brave can't reach container domains** (`ERR_ADDRESS_UNREACHABLE`, both http and https);
  Safari works. Open, not a blocker. Suspects: macOS Local Network permission for Brave
  (Privacy & Security → Local Network; container IPs are 192.168.138.x), then Brave secure DNS.
- **Image pulls over SSH and the keychain.** `~/.docker/config.json` has `credsStore: osxkeychain`
  (Docker Desktop leftover) and the keychain is locked to non-GUI sessions, so every pull over SSH
  failed, even public images. SSH sessions get `DOCKER_CONFIG=~/.docker-ssh` (set in the `.zshenv`
  block when `$SSH_CONNECTION` is set): no credsStore → anonymous pulls; GUI terminals keep the
  keychain and Docker Hub login. The config carries a placeholder `auths` entry because an empty
  config makes the CLI auto-detect `docker-credential-osxkeychain` on PATH. Private registries over
  SSH would need a `docker login` in that session. `verify_1` does a real `docker pull hello-world`.
- `uv venv` venvs have no `pip`; use `uv pip ... --python ~/.venv/bin/python`.
