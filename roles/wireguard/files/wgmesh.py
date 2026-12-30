#!/usr/bin/env python3
"""wgmesh — the WireGuard manager's controller step (no database; the layout is inventory).

Reads, as JSON on stdin, every inventory host's `wireguard_interfaces` (collected by manage.yml):

  {"interfaces": {HOST: [IFACE, ...], ...},   # only hosts that declare interfaces
   "inventory": [HOST, ...],                  # every inventory host (peer `host:` must be one)
   "scope": [HOST, ...],                      # the play's hosts: prune only under these
   "mount": "kv", "prefix": "runtime/wireguard",
   "rotate": ["HOST/IFACE" | "HOST/IFACE:psk" | "HOST/IFACE/PEER", ...], "force_rotate": false,
   "prune": true, "check": false}

checks the layout, makes the keys it needs in Vault (VAULT_ADDR, VAULT_TOKEN), rotates the slots
named, prunes Vault entries the layout no longer has (under the scope hosts only), and prints JSON:

  {"changes": [...], "notes": [...], "servers": {HOST: [...]}, "clients": {HOST: [...]}}

with public keys and Vault paths, never a private or preshared key. Errors exit 1.

"mode": "import" with "confs": {HOST: {IFACE: config text}} reads existing configs into Vault
instead (the one-time step for hand-made tunnels): matched to the layout by tunnel address; the
server key, preshared keys, and the private keys of managed ends read from their hosts. Every
check runs first and nothing is written if any fails; a different value already in Vault needs
"overwrite". Prints {"changes", "notes"} only.

Vault layout (KV v2; every write is a new version, so Vault's metadata is the key history):
  <prefix>/<host>/<iface>              {private_key}                  the server's key
  <prefix>/<host>/<iface>/psk          {preshared_key}                the interface's shared psk
  <prefix>/<host>/<iface>/peers/<peer> {[preshared_key][, private_key]} preshared_key when the
                                        peer has its own (psk: own); private_key when we hold its
                                        end (a managed host, or no public_key given)
PSK: an interface's `psk` is per_peer (default) or shared; a peer's `psk` (own | shared | none)
overrides it. Rotating HOST/IFACE:psk changes every peer that shares it.
A peer's managed_client (default: true when no public_key is given): true = we make its keys;
false = an independent end (public_key given; any preshared key it uses is set in Vault by the
operator, never made here). A rotation that breaks an end without host: needs force_rotate.
"""
import ipaddress
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

IFACE_KEYS = {"name", "address", "port", "endpoint", "enabled", "postup", "nat_out", "psk", "peers"}
PEER_KEYS = {"name", "address", "kind", "allowed", "host", "client_iface", "routes", "keepalive",
             "enabled", "public_key", "psk", "managed_client", "required"}


def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def truthy(v, where):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.lower() in ("true", "yes", "on", "1", "false", "no", "off", "0"):
        return v.lower() in ("true", "yes", "on", "1")
    die(f"{where}: not true/false: {v!r}")


def nets(v, where):
    out = []
    for c in ([v] if isinstance(v, str) else (v or [])):
        try:
            out.append(str(ipaddress.ip_network(str(c), strict=False)))
        except ValueError:
            die(f"{where}: not a network: {c}")
    return out


def layout(req, prefix):
    """The inventory's interfaces → servers and clients (public keys filled in later)."""
    inventory = set(req.get("inventory", []))
    servers, clients = {}, {}
    for host in sorted(req["interfaces"]):
        seen = set()
        for i in req["interfaces"][host] or []:
            w = f"{host}: wireguard_interfaces"
            if not isinstance(i, dict) or "name" not in i:
                die(f"{w}: each entry needs a name")
            w = f"{host}/{i['name']}"
            if set(i) - IFACE_KEYS:
                die(f"{w}: unknown keys {sorted(set(i) - IFACE_KEYS)}")
            for k in ("address", "port", "endpoint"):
                if k not in i:
                    die(f"{w}: {k} is required")
            if i["name"] in seen:
                die(f"{w}: declared twice")
            seen.add(i["name"])
            if len(i["name"]) > 15:
                die(f"{w}: an interface name is at most 15 characters")
            try:
                addr = ipaddress.ip_interface(i["address"])
            except ValueError:
                die(f"{w}: not an address with prefix: {i['address']}")
            net = addr.network
            if net.prefixlen == net.max_prefixlen:
                die(f"{w}: the address needs the tunnel's prefix (e.g. 10.10.0.1/24)")
            postup = i.get("postup", "none")
            if postup not in ("none", "nat"):
                die(f"{w}: postup is none | nat")
            if postup == "nat" and not i.get("nat_out"):
                die(f"{w}: postup nat needs nat_out")
            enabled = truthy(i.get("enabled", True), f"{w}: enabled")
            ipsk = i.get("psk", "per_peer")
            if ipsk not in ("per_peer", "shared"):
                die(f"{w}: psk is per_peer | shared")
            base = f"{prefix}/{host}/{i['name']}"
            peers, names, used = [], set(), {str(addr.ip)}
            for p in i.get("peers") or []:
                if not isinstance(p, dict) or "name" not in p or "address" not in p:
                    die(f"{w}: each peer needs a name and an address")
                pw = f"{w}/{p['name']}"
                if set(p) - PEER_KEYS:
                    die(f"{pw}: unknown keys {sorted(set(p) - PEER_KEYS)}")
                if p["name"] in names:
                    die(f"{pw}: declared twice")
                names.add(p["name"])
                try:
                    pa = ipaddress.ip_address(p["address"])
                except ValueError:
                    die(f"{pw}: not an address: {p['address']} (no prefix)")
                if pa not in net:
                    die(f"{pw}: {pa} is not in {net}")
                if str(pa) in used:
                    die(f"{pw}: {pa} is already used on {w}")
                used.add(str(pa))
                kind = p.get("kind", "host")
                if kind not in ("host", "site", "road"):
                    die(f"{pw}: kind is host | site | road")
                chost = p.get("host", "")
                if chost and inventory and chost not in inventory:
                    die(f"{pw}: host {chost} is not in the inventory")
                # managed_client: we make its keys (default when no public_key is given). Not managed:
                # an independent end (a UniFi gateway, a phone): its public key is given, and any
                # preshared key it uses is set in Vault by the operator, never made here.
                managed = truthy(p.get("managed_client", not p.get("public_key")), f"{pw}: managed_client")
                if managed and p.get("public_key"):
                    die(f"{pw}: managed_client is true (we make its keys), so no public_key")
                if not managed and not p.get("public_key"):
                    die(f"{pw}: managed_client is false, so public_key is required (the device's)")
                if chost and not managed:
                    die(f"{pw}: host means we write its end, so managed_client can't be false")
                ciface = p.get("client_iface", "wg0")
                if len(ciface) > 15:
                    die(f"{pw}: client_iface is at most 15 characters")
                p_on = truthy(p.get("enabled", True), f"{pw}: enabled")
                # required: mesh_verify fails without its handshake; false: reported only
                required = truthy(p.get("required", True), f"{pw}: required")
                keepalive = int(p.get("keepalive", 25))
                vault_path = f"{base}/peers/{p['name']}"
                psk = p.get("psk", "own" if ipsk == "per_peer" else "shared")
                if psk not in ("own", "shared", "none"):
                    die(f"{pw}: psk is own | shared | none")
                psk_path = {"own": vault_path, "shared": f"{base}/psk", "none": ""}[psk]
                peer = {"name": p["name"], "kind": kind, "address": str(pa),
                        "allowed_ips": [f"{pa}/{net.max_prefixlen}"] + nets(p.get("allowed"), f"{pw}: allowed"),
                        "keepalive": keepalive, "enabled": p_on, "client_host": chost,
                        "required": required, "managed": managed, "public_key": p.get("public_key", ""),
                        "vault_path": vault_path, "psk": psk, "psk_path": psk_path}
                peers.append(peer)
                if chost:
                    clients.setdefault(chost, []).append({
                        "iface": ciface, "server_host": host, "server_iface": i["name"], "peer": p["name"],
                        "address": f"{pa}/{net.prefixlen}",
                        "routes": nets(p.get("routes"), f"{pw}: routes") or [str(net)],
                        "endpoint": i["endpoint"], "server_public_key": "", "server_tunnel_ip": str(addr.ip),
                        "keepalive": keepalive, "enabled": p_on and enabled, "public_key": "",
                        "required": required,
                        "vault_path": vault_path, "psk_path": psk_path})
            servers.setdefault(host, []).append({
                "iface": i["name"], "address": str(addr), "network": str(net), "port": int(i["port"]),
                "endpoint": i["endpoint"], "enabled": enabled, "postup": postup,
                "nat_out": i.get("nat_out", ""), "public_key": "", "vault_path": base, "psk": ipsk,
                "psk_path": f"{base}/psk", "peers": peers})
    return servers, clients


class Vault:
    def __init__(self, mount):
        self.addr = os.environ.get("VAULT_ADDR", "").rstrip("/")
        self.token = os.environ.get("VAULT_TOKEN", "")
        if not self.addr or not self.token:
            die("VAULT_ADDR and VAULT_TOKEN must be set (source ~/.secrets/LabProvision)")
        self.mount = mount

    def _req(self, method, path, body=None):
        req = urllib.request.Request(f"{self.addr}/v1/{self.mount}/{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Vault-Token": self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            die(f"Vault {method} {self.mount}/{path}: HTTP {e.code}")
        except urllib.error.URLError as e:
            die(f"Vault {self.addr}: {e.reason}")

    def get(self, path):
        r = self._req("GET", f"data/{path}")
        return ((r or {}).get("data") or {}).get("data") or {}

    def put(self, path, data):
        self._req("POST", f"data/{path}", {"data": data})

    def list(self, path):
        r = self._req("LIST", f"metadata/{path}")
        return ((r or {}).get("data") or {}).get("keys", [])

    def delete(self, path):
        self._req("DELETE", f"metadata/{path}")


def wg(*args, stdin=None):
    try:
        return subprocess.run(["wg", *args], input=stdin, capture_output=True, text=True, check=True).stdout.strip()
    except FileNotFoundError:
        die("wg not found on the controller (install wireguard-tools)")


def pubkey(priv):
    return wg("pubkey", stdin=priv + "\n")


def keys(req, servers, clients):
    vault = Vault(req.get("mount", "kv"))
    prefix, check = req.get("prefix", "runtime/wireguard"), bool(req.get("check"))
    rotate = set(req.get("rotate") or [])
    force = bool(req.get("force_rotate"))
    known, changes, notes = set(), [], []
    where = lambda path: f"{req.get('mount', 'kv')}/{path}"

    def guard(slot, ends):
        """Refuse a rotation that breaks ends Ansible can't update, unless forced."""
        if slot in rotate and ends and not force:
            die(f"rotate {slot}: breaks {sorted(ends)} until updated by hand (no host:); "
                f"add -e wireguard_rotate_force=true to go ahead")
        if slot in rotate and ends:
            notes.append(f"{slot} rotated: update {sorted(ends)} by hand (new values in Vault)")

    for host, ifaces in servers.items():
        for i in ifaces:
            slot = f"{host}/{i['iface']}"
            known.add(slot)
            # ends we can't update: no host: (an independent device, or a managed end installed by hand)
            by_hand = {p["name"] for p in i["peers"] if not p["client_host"] and p["enabled"]}
            guard(slot, by_hand)
            have = vault.get(i["vault_path"])
            if slot in rotate or not have.get("private_key"):
                changes.append(f"{slot} {'rotated' if slot in rotate else 'created'}")
                if not check:
                    have = {"private_key": wg("genkey")}
                    vault.put(i["vault_path"], have)
            i["public_key"] = pubkey(have["private_key"]) if have.get("private_key") else ""
            # the interface's shared preshared key: only while a peer uses it
            sharing = [p for p in i["peers"] if p["psk"] == "shared"]
            if sharing:
                kslot = f"{slot}:psk"
                known.add(kslot)
                guard(kslot, {p["name"] for p in sharing if not p["client_host"]})
                have = vault.get(i["psk_path"])
                independent = sorted(p["name"] for p in sharing if not p["managed"])
                if not have.get("preshared_key") and independent and kslot not in rotate:
                    die(f"{kslot}: shared by {independent} (managed_client false): set it in Vault at "
                        f"{where(i['psk_path'])} (key preshared_key), the value the devices have")
                if kslot in rotate or not have.get("preshared_key"):
                    changes.append(f"{kslot} {'rotated' if kslot in rotate else 'created'}")
                    if not check:
                        vault.put(i["psk_path"], {"preshared_key": wg("genpsk")})
            for p in i["peers"]:
                pslot = f"{slot}/{p['name']}"
                managed = p.pop("managed")
                if not (managed or p["psk"] == "own"):   # nothing of this peer's in Vault
                    if pslot in rotate:
                        die(f"rotate {pslot}: nothing to rotate (its key is its own, its psk is "
                            f"{p['psk']}{'; rotate ' + slot + ':psk' if p['psk'] == 'shared' else ''})")
                    continue
                known.add(pslot)
                guard(pslot, set() if p["client_host"] else {p["name"]})
                have = vault.get(p["vault_path"])
                new = dict(have)
                if managed and (pslot in rotate or not have.get("private_key")):
                    new["private_key"] = wg("genkey")
                if p["psk"] == "own":
                    if not managed and not have.get("preshared_key") and pslot not in rotate:
                        die(f"{pslot}: managed_client false: set its preshared key in Vault at "
                            f"{where(p['vault_path'])} (key preshared_key), the value the device has")
                    if pslot in rotate or not have.get("preshared_key"):
                        new["preshared_key"] = wg("genpsk")
                else:
                    new.pop("preshared_key", None)       # moved to shared or none
                if not managed:
                    new.pop("private_key", None)         # the device holds its own
                if new != have:
                    changes.append(f"{pslot} {'rotated' if pslot in rotate else 'created' if not have else 'updated'}")
                    if not check:
                        vault.put(p["vault_path"], new)
                        have = new
                if managed:     # empty only under --check when the key isn't made yet
                    p["public_key"] = pubkey(have["private_key"]) if have.get("private_key") else ""
                if managed and not p["client_host"]:
                    notes.append(f"{pslot}: managed, no host: its end is installed by hand from Vault")

    # client ends: the server's public key and the peer's own, from the server side
    by_path = {i["vault_path"]: i for ifs in servers.values() for i in ifs}
    for cl in clients.values():
        for c in cl:
            srv = by_path[c["vault_path"].rsplit("/peers/", 1)[0]]
            c["server_public_key"] = srv["public_key"]
            c["public_key"] = next(p["public_key"] for p in srv["peers"] if p["name"] == c["peer"])

    if req.get("prune"):
        # only under the play's hosts: a host missing from this inventory keeps its keys
        for h in [x.rstrip("/") for x in vault.list(prefix) if x.endswith("/")]:
            if h not in set(req.get("scope", [])):
                continue
            for f in vault.list(f"{prefix}/{h}"):
                if f.endswith("/"):        # an interface's peers and shared psk
                    if "psk" in vault.list(f"{prefix}/{h}/{f}") and f"{h}/{f.rstrip('/')}:psk" not in known:
                        changes.append(f"{h}/{f.rstrip('/')}:psk pruned from Vault")
                        if not check:
                            vault.delete(f"{prefix}/{h}/{f}psk")
                    for pn in vault.list(f"{prefix}/{h}/{f}peers"):
                        pslot = f"{h}/{f.rstrip('/')}/{pn.rstrip('/')}"
                        if pslot not in known:
                            changes.append(f"{pslot} pruned from Vault")
                            if not check:
                                vault.delete(f"{prefix}/{h}/{f}peers/{pn.rstrip('/')}")
                elif f"{h}/{f}" not in known:
                    changes.append(f"{h}/{f} pruned from Vault")
                    if not check:
                        vault.delete(f"{prefix}/{h}/{f}")

    bad = rotate - known
    if bad:
        die(f"rotate: no such slot {sorted(bad)} (HOST/IFACE, HOST/IFACE:psk or HOST/IFACE/PEER)")
    return changes, notes


def parse_conf(text):
    """A wg-quick config → {interface: {...}, peers: [{...}]}. Comment lines (a commented-out
    peer) are skipped. Keys are kept in memory only."""
    out, cur = {"interface": {}, "peers": []}, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower() == "[interface]":
            cur = out["interface"]
        elif line.lower() == "[peer]":
            cur = {}
            out["peers"].append(cur)
        elif "=" in line and cur is not None:
            k, v = line.split("=", 1)
            cur[k.strip().lower()] = v.strip()
    for p in out["peers"]:
        p["allowed"] = [x.strip() for x in p.get("allowedips", "").split(",") if x.strip()]
    return out


def import_keys(req, servers, clients):
    """Read existing configs (req["confs"][host][iface] = text) into Vault, matched to the layout
    by tunnel address. Everything is checked first; nothing is written if anything is wrong."""
    vault = Vault(req.get("mount", "kv"))
    check, overwrite = bool(req.get("check")), bool(req.get("overwrite"))
    confs = req.get("confs") or {}
    where = lambda path: f"{req.get('mount', 'kv')}/{path}"
    errors, notes, writes = [], [], {}        # writes: path -> {field: value}

    def want(path, field, value, what):
        writes.setdefault(path, {})[field] = (value, what)

    for host, ifaces in servers.items():
        for i in ifaces:
            slot = f"{host}/{i['iface']}"
            text = (confs.get(host) or {}).get(i["iface"])
            if text is None:
                notes.append(f"{slot}: no /etc/wireguard/{i['iface']}.conf on {host}: nothing to import (keys made at apply)")
                continue
            c = parse_conf(text)
            ci = c["interface"]
            if not ci.get("privatekey"):
                errors.append(f"{slot}: the config has no PrivateKey")
                continue
            server_pub = pubkey(ci["privatekey"])
            want(i["vault_path"], "private_key", ci["privatekey"], f"{slot} server key")
            if ci.get("address", "").split(",")[0].strip() != i["address"]:
                notes.append(f"{slot}: Address {ci.get('address')} in the config, {i['address']} in the layout: apply changes it")
            if str(ci.get("listenport", "")) != str(i["port"]):
                notes.append(f"{slot}: ListenPort {ci.get('listenport')} in the config, {i['port']} in the layout: apply changes it")
            by_addr = {}
            for cp in c["peers"]:
                a = next((x.split("/")[0] for x in cp["allowed"] if x.endswith(("/32", "/128"))), None)
                if a:
                    by_addr[a] = cp
            shared_psks = {}
            for p in i["peers"]:
                pslot = f"{slot}/{p['name']}"
                cp = by_addr.pop(p["address"], None)
                if cp is None:
                    notes.append(f"{pslot}: not in the config: new keys at apply")
                    continue
                extra = sorted(set(cp["allowed"]) - {f"{p['address']}/32", f"{p['address']}/128"})
                if extra != sorted(p["allowed_ips"][1:]):
                    notes.append(f"{pslot}: AllowedIPs extra {extra} in the config, {p['allowed_ips'][1:]} in the layout: apply changes it")
                psk = cp.get("presharedkey", "")
                if p["psk"] == "own":
                    if psk:
                        want(p["vault_path"], "preshared_key", psk, f"{pslot} preshared key")
                    else:
                        errors.append(f"{pslot}: no PresharedKey in the config; set psk: none in the layout")
                elif p["psk"] == "shared":
                    if psk:
                        shared_psks[p["name"]] = psk
                    else:
                        errors.append(f"{pslot}: no PresharedKey in the config, but the layout says shared")
                elif psk:
                    notes.append(f"{pslot}: the config has a PresharedKey; the layout says none: apply drops it")
                if p["managed"] and p["client_host"]:
                    cl = next((x for x in clients.get(p["client_host"], []) if x["vault_path"] == p["vault_path"]), None)
                    ctext = (confs.get(p["client_host"]) or {}).get(cl["iface"]) if cl else None
                    if ctext is None:
                        errors.append(f"{pslot}: no /etc/wireguard/{cl['iface'] if cl else '?'}.conf on {p['client_host']} to read its key from")
                        continue
                    cc = parse_conf(ctext)
                    cpriv = cc["interface"].get("privatekey", "")
                    if not cpriv or pubkey(cpriv) != cp.get("publickey"):
                        errors.append(f"{pslot}: the key on {p['client_host']} doesn't match the server's peer entry")
                        continue
                    cpeer = cc["peers"][0] if cc["peers"] else {}
                    if cpeer.get("publickey") != server_pub:
                        errors.append(f"{pslot}: {p['client_host']}'s config points at another server key")
                    if cpeer.get("presharedkey", "") != psk:
                        errors.append(f"{pslot}: the preshared keys on the two ends differ")
                    want(p["vault_path"], "private_key", cpriv, f"{pslot} key (from {p['client_host']})")
                elif p["managed"]:
                    have = vault.get(p["vault_path"])
                    if have.get("private_key") and pubkey(have["private_key"]) == cp.get("publickey"):
                        continue
                    errors.append(f"{pslot}: managed_client true without host:, and its private key is on that "
                                  f"machine. Give host: (read from there), or set managed_client: false with "
                                  f"public_key: {cp.get('publickey')}")
                elif p["public_key"] != cp.get("publickey"):
                    errors.append(f"{pslot}: public_key in the layout isn't the config's; the config has "
                                  f"{cp.get('publickey')}")
            if len(set(shared_psks.values())) > 1:
                errors.append(f"{slot}:psk: the peers sharing it have different PresharedKeys in the config "
                              f"({len(set(shared_psks.values()))} values); give the odd ones psk: own")
            elif shared_psks:
                want(i["psk_path"], "preshared_key", next(iter(shared_psks.values())), f"{slot} shared preshared key")
            for a in sorted(by_addr):
                notes.append(f"{slot}: peer {a} is in the config, not the layout: apply drops it")

    # existing Vault values: equal is fine; different needs overwrite
    planned = {}
    for path, fields in writes.items():
        have = vault.get(path)
        new = dict(have)
        for field, (value, what) in fields.items():
            if have.get(field) and have[field] != value and not overwrite:
                errors.append(f"{what}: Vault ({where(path)}) already has a different value; "
                              f"-e wireguard_import_overwrite=true to replace it")
            new[field] = value
        if new != have:
            planned[path] = (new, sorted(w for _, w in fields.values()))
    if errors:
        die("import refused, nothing written:\n  " + "\n  ".join(errors))
    changes = []
    for path, (new, what) in sorted(planned.items()):
        changes.append(f"imported {', '.join(what)}")
        if not check:
            vault.put(path, new)
    return changes, notes


def main():
    try:
        req = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        die(f"stdin is not JSON: {e}")
    if not isinstance(req.get("interfaces"), dict):
        die("stdin needs 'interfaces': {host: [...]}")
    servers, clients = layout(req, req.get("prefix", "runtime/wireguard"))
    for host, cl in clients.items():
        names = [c["iface"] for c in cl] + [s["iface"] for s in servers.get(host, [])]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            die(f"{host}: two interfaces named {dup} (set client_iface on the peer)")
    if req.get("mode") == "import":
        changes, notes = import_keys(req, servers, clients)
        print(json.dumps({"changes": changes, "notes": notes}, indent=1))
        return
    changes, notes = keys(req, servers, clients)
    print(json.dumps({"changes": changes, "notes": notes, "servers": servers, "clients": clients}, indent=1))


if __name__ == "__main__":
    main()
