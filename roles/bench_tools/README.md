# bench_tools

A shelf of test tools on a Docker host, run on demand through one wrapper. Each run leaves its
output and a `meta.json` in its own folder, and nothing running afterwards. Built for
solti-builder's `test-bench` recipe: a host on the target's network that recipe tests probe from.

This role looks at a host **from the outside**. `claude_sectest` audits one from the inside.

## Tools

| Tool | From | Output in the run folder |
|---|---|---|
| `nmap` | `instrumentisto/nmap`, pinned by digest | `nmap.xml`, `nmap.json` (hosts, ports, state, service) |
| `testssl` | `drwetter/testssl.sh`, pinned by digest | `testssl.json` |
| `nuclei` | `projectdiscovery/nuclei`, pinned by digest | `nuclei.jsonl` (empty = no findings) |
| `swaks` | Debian package | `swaks.txt`, `swaks.json` (exit code + transcript) |

Every run also writes `meta.json`: tool, image with digest, target, arguments, start and end
times (UTC), the tool's exit code, whether it timed out, and for nuclei the templates version
and checksum. Container output goes to `<tool>.log`.

## Use

```bash
bench-run --list
bench-run nmap 192.168.55.21                       # default: -Pn --top-ports 100
bench-run nmap 192.168.55.21 -Pn -p 1-65535        # your arguments replace the default
bench-run testssl 192.168.55.21:443
bench-run nuclei https://192.168.55.21/ -severity medium,high,critical
bench-run swaks 192.168.55.21 --to postmaster@example.test --quit-after RCPT
bench-run nuclei --update                          # newer templates, only when asked
```

The last line printed is the run folder (`/srv/bench/results/<UTC time>-<tool>/`), so a test
can run, take that line, and read the JSON.

**Exit codes:** 0 = the run finished (the tool's own exit code is in `meta.json`; testssl exits
non-zero when it has findings), 2 = refused or usage, 3 = timed out or no output.

## The target guard

The wrapper runs only against `bench_tools_allowed_targets` (default `192.168.55.0/24`).
- Names are resolved, and every address must be inside.
- Arguments that look like addresses, networks or URLs are checked too.
- A refused run creates no folder and runs nothing.

It catches mistakes, for example a typo'd address or a pasted public URL. It is not a sandbox:
a hostname hidden in a tool option gets through.

## Same tools, same results

- Images are pulled by digest (`bench_tools_images`). To move a tool, change tag and digest
  together, then rerun the recipe tests.
- nuclei templates are fetched on first install only. After that they change only with
  `bench-run nuclei --update`, so a test gives the same answer until someone picks newer
  templates. Each nuclei run records which templates it used.

## Variables

| Variable | Default | |
|---|---|---|
| `bench_tools_state` | `present` | `present` / `absent` |
| `bench_tools_owner` | login user | runs the tools, owns the results; must be in the `docker` group |
| `bench_tools_root` | `/srv/bench` | results, templates, nuclei's home |
| `bench_tools_allowed_targets` | `[192.168.55.0/24]` | networks or addresses |
| `bench_tools_keep_days` | `30` | older results are deleted on the next run |
| `bench_tools_timeout` | `1800` | seconds; the container is killed after this |
| `bench_tools_images` | see defaults | image, tag, digest, expected `--version` text |
| `bench_tools_packages` | `[swaks]` | from the distribution |
| `bench_tools_guard_allowed_probe` | `ansible_host` | an allowed target for verify level 1 (never scanned) |
| `bench_tools_remove_data` | `false` | `absent` also deletes results and templates |

## Verify

```yaml
- ansible.builtin.include_role:
    name: jackaltx.solti_ensemble.bench_tools
    tasks_from: verify
```

- **Level 0:** each tool answers `--version` through the wrapper at the pinned version, the
  images are present by digest, and the nuclei templates have a recorded version.
- **Level 1:** the guard refuses a target outside the list, both as the target and as an extra
  argument, and creates no run. The probes are in 192.0.2.0/24 (documentation-only addresses,
  never routed), so a broken guard still scans nothing real.

## Adding a tool

1. Add an image (with digest) to `bench_tools_images`, or a package to `bench_tools_packages`.
2. Add one entry to `TOOLS` in `files/bench-run`: its arguments, its output file, and its
   version command.

## Requirements

Debian with Docker (solti-docker `prepare-docker-host.yml`), Python 3 on the host. The owner
is in the `docker` group.
