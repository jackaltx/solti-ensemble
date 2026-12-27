#!/usr/bin/env python3
"""wgdb — the WireGuard manager's database (SQLite), run on the Ansible controller.

The database says which WireGuard interfaces exist on which host and who their peers are. It
holds public keys only; private and preshared keys live in Vault (the role's keys.yml writes them
and records the public key here). Ansible reads `export`.

  wgdb.py --db FILE init
  wgdb.py --db FILE iface add HOST IFACE --address 10.10.0.1/24 --port 51820 --endpoint H:P
                         [--disabled] [--postup nat --nat-out eth0] [--exist-ok]
  wgdb.py --db FILE iface set HOST IFACE [--enabled yes|no] [--endpoint H:P] [--postup none|nat]
  wgdb.py --db FILE iface rm HOST IFACE
  wgdb.py --db FILE peer add HOST IFACE NAME [--address auto|A.B.C.D] [--allowed CIDR,...]
                         [--client-host INVHOST [--client-iface wg0] [--routes CIDR,...]]
                         [--kind host|site|road] [--keepalive 25] [--public-key KEY]
                         [--disabled] [--exist-ok]
  wgdb.py --db FILE peer set HOST IFACE NAME [--enabled yes|no] [--allowed ...] [--routes ...]
  wgdb.py --db FILE peer rm HOST IFACE NAME
  wgdb.py --db FILE key set HOST IFACE [PEER] --public KEY [--event TEXT]
  wgdb.py --db FILE keys [--mount kv] [--vault-prefix runtime/wireguard] [--rotate SLOT ...]
                         [--prune] [--check]
        makes the keys each interface and peer needs, in Vault (VAULT_ADDR, VAULT_TOKEN), and
        records the public keys here. SLOT is HOST/IFACE (the server's own key: every client
        changes with it) or HOST/IFACE/PEER. --prune deletes Vault entries under the prefix that
        the database no longer has. Never prints a key.
  wgdb.py --db FILE list
  wgdb.py --db FILE export [--vault-prefix runtime/wireguard]
  wgdb.py --db FILE dump [--out FILE.sql]

Commands that change something print "changed: ..." and those that don't print "ok: ...", so
Ansible can tell (changed_when). Errors exit 1 with a message.
"""
import argparse
import datetime
import ipaddress
import json
import os
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request

SCHEMA = """
CREATE TABLE IF NOT EXISTS interfaces (
  id INTEGER PRIMARY KEY,
  host TEXT NOT NULL,             -- the Ansible inventory host that runs this interface
  name TEXT NOT NULL,             -- wg0, wg1 ...
  address TEXT NOT NULL,          -- the server's tunnel address with prefix, 10.10.0.1/24
  port INTEGER NOT NULL,
  endpoint TEXT NOT NULL,         -- what clients dial: name-or-address:port
  enabled INTEGER NOT NULL DEFAULT 1,
  postup TEXT NOT NULL DEFAULT 'none',   -- none | nat
  nat_out TEXT NOT NULL DEFAULT '',      -- outgoing interface for nat
  public_key TEXT NOT NULL DEFAULT '',
  UNIQUE (host, name)
);
CREATE TABLE IF NOT EXISTS peers (
  id INTEGER PRIMARY KEY,
  iface_id INTEGER NOT NULL REFERENCES interfaces(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'host',     -- host | site | road
  address TEXT NOT NULL,                 -- the peer's tunnel address, no prefix
  allowed_ips TEXT NOT NULL DEFAULT '',  -- extra networks behind the peer (site peers), comma list
  client_host TEXT NOT NULL DEFAULT '',  -- inventory host whose end we manage ('' = not managed)
  client_iface TEXT NOT NULL DEFAULT 'wg0',
  routes TEXT NOT NULL DEFAULT '',       -- what the client sends into the tunnel ('' = the server's network)
  keepalive INTEGER NOT NULL DEFAULT 25,
  enabled INTEGER NOT NULL DEFAULT 1,
  public_key TEXT NOT NULL DEFAULT '',
  UNIQUE (iface_id, name),
  UNIQUE (iface_id, address)
);
CREATE TABLE IF NOT EXISTS key_events (
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,
  host TEXT NOT NULL,
  iface TEXT NOT NULL,
  peer TEXT NOT NULL DEFAULT '',
  public_key TEXT NOT NULL,
  event TEXT NOT NULL DEFAULT 'set',
  by TEXT NOT NULL DEFAULT ''
);
"""


def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def connect(path, create=False):
    if not create and not os.path.exists(path):
        die(f"no database {path} (run init)")
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def yesno(v):
    if v is None:
        return None
    if v.lower() in ("yes", "y", "true", "1", "on"):
        return 1
    if v.lower() in ("no", "n", "false", "0", "off"):
        return 0
    die(f"not yes/no: {v}")


def cidrs(text):
    out = []
    for c in [x.strip() for x in (text or "").split(",") if x.strip()]:
        try:
            out.append(str(ipaddress.ip_network(c, strict=False)))
        except ValueError:
            die(f"not a network: {c}")
    return ",".join(out)


def get_iface(db, host, name):
    row = db.execute("SELECT * FROM interfaces WHERE host=? AND name=?", (host, name)).fetchone()
    if row is None:
        die(f"no interface {host}/{name}")
    return row


def iface_add(db, a):
    try:
        iface = ipaddress.ip_interface(a.address)
    except ValueError:
        die(f"not an address with prefix: {a.address}")
    if iface.network.prefixlen == iface.max_prefixlen:
        die("the server address needs the tunnel's prefix (e.g. 10.10.0.1/24)")
    if a.postup not in ("none", "nat"):
        die("--postup: none | nat")
    if a.postup == "nat" and not a.nat_out:
        die("--postup nat needs --nat-out")
    new = (str(iface), a.port, a.endpoint, 0 if a.disabled else 1, a.postup, a.nat_out or "")
    row = db.execute("SELECT * FROM interfaces WHERE host=? AND name=?", (a.host, a.iface)).fetchone()
    if row is not None:
        have = (row["address"], row["port"], row["endpoint"], row["enabled"], row["postup"], row["nat_out"])
        if a.exist_ok and have == new:
            return f"ok: interface {a.host}/{a.iface}"
        die(f"interface {a.host}/{a.iface} exists" + (" with other values" if a.exist_ok else ""))
    db.execute("INSERT INTO interfaces (host, name, address, port, endpoint, enabled, postup, nat_out)"
               " VALUES (?,?,?,?,?,?,?,?)", (a.host, a.iface) + new)
    return f"changed: interface {a.host}/{a.iface} added"


def iface_set(db, a):
    row = get_iface(db, a.host, a.iface)
    upd = {}
    if a.enabled is not None:
        upd["enabled"] = yesno(a.enabled)
    if a.endpoint:
        upd["endpoint"] = a.endpoint
    if a.postup:
        if a.postup not in ("none", "nat"):
            die("--postup: none | nat")
        upd["postup"] = a.postup
    if a.nat_out is not None:
        upd["nat_out"] = a.nat_out
    if (upd.get("postup", row["postup"]) == "nat") and not upd.get("nat_out", row["nat_out"]):
        die("postup nat needs --nat-out")
    upd = {k: v for k, v in upd.items() if row[k] != v}
    if not upd:
        return f"ok: interface {a.host}/{a.iface}"
    db.execute("UPDATE interfaces SET " + ", ".join(f"{k}=?" for k in upd) + " WHERE id=?",
               list(upd.values()) + [row["id"]])
    return f"changed: interface {a.host}/{a.iface} " + ", ".join(f"{k}={v}" for k, v in upd.items())


def iface_rm(db, a):
    row = db.execute("SELECT id FROM interfaces WHERE host=? AND name=?", (a.host, a.iface)).fetchone()
    if row is None:
        return f"ok: no interface {a.host}/{a.iface}"
    db.execute("DELETE FROM interfaces WHERE id=?", (row["id"],))
    return f"changed: interface {a.host}/{a.iface} removed (and its peers)"


def next_address(db, iface):
    net = ipaddress.ip_interface(iface["address"]).network
    used = {iface["address"].split("/")[0]}
    used |= {r["address"] for r in db.execute("SELECT address FROM peers WHERE iface_id=?", (iface["id"],))}
    for ip in net.hosts():
        if str(ip) not in used:
            return str(ip)
    die(f"no free address in {net}")


def peer_add(db, a):
    iface = get_iface(db, a.host, a.iface)
    net = ipaddress.ip_interface(iface["address"]).network
    if a.kind not in ("host", "site", "road"):
        die("--kind: host | site | road")
    row = db.execute("SELECT * FROM peers WHERE iface_id=? AND name=?", (iface["id"], a.name)).fetchone()
    if row is not None:
        if a.exist_ok:
            return f"ok: peer {a.host}/{a.iface}/{a.name}"
        die(f"peer {a.host}/{a.iface}/{a.name} exists")
    address = next_address(db, iface) if a.address in (None, "auto") else a.address
    try:
        if ipaddress.ip_address(address) not in net:
            die(f"{address} is not in {net}")
    except ValueError:
        die(f"not an address: {address}")
    if a.client_iface and len(a.client_iface) > 15:
        die("--client-iface: at most 15 characters")
    try:
        db.execute("INSERT INTO peers (iface_id, name, kind, address, allowed_ips, client_host, client_iface,"
                   " routes, keepalive, enabled, public_key) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (iface["id"], a.name, a.kind, address, cidrs(a.allowed), a.client_host or "",
                    a.client_iface or "wg0", cidrs(a.routes), a.keepalive, 0 if a.disabled else 1,
                    a.public_key or ""))
    except sqlite3.IntegrityError as e:
        die(f"peer {a.name}: {e}")
    return f"changed: peer {a.host}/{a.iface}/{a.name} added at {address}"


def peer_set(db, a):
    iface = get_iface(db, a.host, a.iface)
    row = db.execute("SELECT * FROM peers WHERE iface_id=? AND name=?", (iface["id"], a.name)).fetchone()
    if row is None:
        die(f"no peer {a.host}/{a.iface}/{a.name}")
    upd = {}
    if a.enabled is not None:
        upd["enabled"] = yesno(a.enabled)
    if a.allowed is not None:
        upd["allowed_ips"] = cidrs(a.allowed)
    if a.routes is not None:
        upd["routes"] = cidrs(a.routes)
    if a.keepalive is not None:
        upd["keepalive"] = a.keepalive
    upd = {k: v for k, v in upd.items() if row[k] != v}
    if not upd:
        return f"ok: peer {a.host}/{a.iface}/{a.name}"
    db.execute("UPDATE peers SET " + ", ".join(f"{k}=?" for k in upd) + " WHERE id=?",
               list(upd.values()) + [row["id"]])
    return f"changed: peer {a.host}/{a.iface}/{a.name} " + ", ".join(f"{k}={v}" for k, v in upd.items())


def peer_rm(db, a):
    iface = get_iface(db, a.host, a.iface)
    cur = db.execute("DELETE FROM peers WHERE iface_id=? AND name=?", (iface["id"], a.name))
    if cur.rowcount == 0:
        return f"ok: no peer {a.host}/{a.iface}/{a.name}"
    return f"changed: peer {a.host}/{a.iface}/{a.name} removed"


def key_set(db, a):
    iface = get_iface(db, a.host, a.iface)
    if a.peer:
        row = db.execute("SELECT * FROM peers WHERE iface_id=? AND name=?", (iface["id"], a.peer)).fetchone()
        if row is None:
            die(f"no peer {a.host}/{a.iface}/{a.peer}")
        table, rid = "peers", row["id"]
    else:
        row, table, rid = iface, "interfaces", iface["id"]
    if row["public_key"] == a.public:
        return f"ok: key {a.host}/{a.iface}/{a.peer or ''}"
    db.execute(f"UPDATE {table} SET public_key=? WHERE id=?", (a.public, rid))
    db.execute("INSERT INTO key_events (at, host, iface, peer, public_key, event, by) VALUES (?,?,?,?,?,?,?)",
               (datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), a.host, a.iface,
                a.peer or "", a.public, a.event, os.environ.get("USER", "")))
    return f"changed: key {a.host}/{a.iface}/{a.peer or ''} {a.event}"


def export(db, prefix):
    servers, clients = {}, {}
    for i in db.execute("SELECT * FROM interfaces ORDER BY host, name"):
        net = ipaddress.ip_interface(i["address"]).network
        base = f"{prefix}/{i['host']}/{i['name']}"
        peers = []
        for p in db.execute("SELECT * FROM peers WHERE iface_id=? ORDER BY name", (i["id"],)):
            allowed = [f"{p['address']}/{net.max_prefixlen}"] + [x for x in p["allowed_ips"].split(",") if x]
            peer = {"name": p["name"], "kind": p["kind"], "address": p["address"], "allowed_ips": allowed,
                    "keepalive": p["keepalive"], "enabled": bool(p["enabled"]), "public_key": p["public_key"],
                    "client_host": p["client_host"], "vault_path": f"{base}/peers/{p['name']}"}
            peers.append(peer)
            if p["client_host"]:
                clients.setdefault(p["client_host"], []).append({
                    "iface": p["client_iface"], "server_host": i["host"], "server_iface": i["name"],
                    "peer": p["name"], "address": f"{p['address']}/{net.prefixlen}",
                    "routes": [x for x in p["routes"].split(",") if x] or [str(net)],
                    "endpoint": i["endpoint"], "server_public_key": i["public_key"],
                    "server_tunnel_ip": i["address"].split("/")[0],
                    "keepalive": p["keepalive"], "enabled": bool(p["enabled"] and i["enabled"]),
                    "public_key": p["public_key"], "vault_path": f"{base}/peers/{p['name']}"})
        servers.setdefault(i["host"], []).append({
            "iface": i["name"], "address": i["address"], "network": str(net), "port": i["port"],
            "endpoint": i["endpoint"], "enabled": bool(i["enabled"]), "postup": i["postup"],
            "nat_out": i["nat_out"], "public_key": i["public_key"], "vault_path": base, "peers": peers})
    hosts = sorted(set(servers) | set(clients))
    return {"hosts": hosts, "servers": servers, "clients": clients}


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
        return (r or {}).get("data", {}).get("data") if r else None

    def put(self, path, data):
        self._req("POST", f"data/{path}", {"data": data})

    def list(self, path):
        r = self._req("LIST", f"metadata/{path}")
        return (r or {}).get("data", {}).get("keys", []) if r else []

    def delete(self, path):
        self._req("DELETE", f"metadata/{path}")


def wg(*args, stdin=None):
    try:
        return subprocess.run(["wg", *args], input=stdin, capture_output=True, text=True, check=True).stdout.strip()
    except FileNotFoundError:
        die("wg not found on the controller (install wireguard-tools)")


def keypair():
    priv = wg("genkey")
    return priv, wg("pubkey", stdin=priv + "\n")


def keys(db, a):
    vault = Vault(a.mount)
    data = export(db, a.vault_prefix)
    rotate = set(a.rotate or [])
    known = set()
    out = []
    for host, ifaces in data["servers"].items():
        for i in ifaces:
            slot = f"{host}/{i['iface']}"
            known.add(slot)
            have = vault.get(i["vault_path"]) or {}
            pub = wg("pubkey", stdin=have["private_key"] + "\n") if have.get("private_key") else ""
            if slot in rotate or not pub:
                event = "rotated" if slot in rotate else "created"
                out.append(f"changed: {slot} {event}")
                if not a.check:
                    priv, pub = keypair()
                    vault.put(i["vault_path"], {"private_key": priv})
                    key_set(db, argparse.Namespace(host=host, iface=i["iface"], peer=None, public=pub, event=event))
            elif pub != i["public_key"]:
                out.append(f"changed: {slot} public key recorded")
                if not a.check:
                    key_set(db, argparse.Namespace(host=host, iface=i["iface"], peer=None, public=pub, event="recorded"))
            for p in i["peers"]:
                pslot = f"{slot}/{p['name']}"
                known.add(pslot)
                have = vault.get(p["vault_path"]) or {}
                # our end is managed, or no public key was given: we hold the peer's private key
                own = bool(p["client_host"]) or not p["public_key"] or bool(have.get("private_key"))
                pub = wg("pubkey", stdin=have["private_key"] + "\n") if have.get("private_key") else ""
                need = pslot in rotate or not have.get("preshared_key") or (own and not pub)
                if need:
                    event = "rotated" if pslot in rotate else "created"
                    out.append(f"changed: {pslot} {event}")
                    if not a.check:
                        new = {"preshared_key": wg("genpsk")}
                        if own:
                            new["private_key"], pub = keypair()
                        vault.put(p["vault_path"], new)
                        if own:
                            key_set(db, argparse.Namespace(host=host, iface=i["iface"], peer=p["name"], public=pub, event=event))
                elif own and pub != p["public_key"]:
                    out.append(f"changed: {pslot} public key recorded")
                    if not a.check:
                        key_set(db, argparse.Namespace(host=host, iface=i["iface"], peer=p["name"], public=pub, event="recorded"))
    if a.prune:
        for h in vault.list(a.vault_prefix):
            for f in vault.list(f"{a.vault_prefix}/{h}"):
                slot = f"{h.rstrip('/')}/{f.rstrip('/')}"
                if f.endswith("/"):        # an interface with peers below it
                    for pn in vault.list(f"{a.vault_prefix}/{h}{f}peers"):
                        pslot = f"{slot}/{pn.rstrip('/')}"
                        if pslot not in known:
                            out.append(f"changed: {pslot} pruned from Vault")
                            if not a.check:
                                vault.delete(f"{a.vault_prefix}/{h}{f}peers/{pn.rstrip('/')}")
                elif slot not in known:
                    out.append(f"changed: {slot} pruned from Vault")
                    if not a.check:
                        vault.delete(f"{a.vault_prefix}/{slot}")
    bad = rotate - known
    if bad:
        die(f"--rotate: no such slot {sorted(bad)}")
    return "\n".join(out) or "ok: keys"


def listing(db):
    lines = []
    for i in db.execute("SELECT * FROM interfaces ORDER BY host, name"):
        lines.append(f"{i['host']}/{i['name']} {i['address']} :{i['port']} endpoint={i['endpoint']}"
                     f" {'on' if i['enabled'] else 'OFF'} postup={i['postup']} key={'yes' if i['public_key'] else 'no'}")
        for p in db.execute("SELECT * FROM peers WHERE iface_id=? ORDER BY name", (i["id"],)):
            extra = f" +{p['allowed_ips']}" if p["allowed_ips"] else ""
            end = f" managed@{p['client_host']}:{p['client_iface']}" if p["client_host"] else ""
            lines.append(f"  {p['name']} ({p['kind']}) {p['address']}{extra}{end}"
                         f" {'on' if p['enabled'] else 'OFF'} key={'yes' if p['public_key'] else 'no'}")
    return "\n".join(lines) or "(empty)"


def main():
    ap = argparse.ArgumentParser(description="WireGuard manager database")
    ap.add_argument("--db", required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("list")
    ex = sub.add_parser("export")
    ex.add_argument("--vault-prefix", default="runtime/wireguard")
    ky = sub.add_parser("keys")
    ky.add_argument("--mount", default="kv")
    ky.add_argument("--vault-prefix", default="runtime/wireguard")
    ky.add_argument("--rotate", nargs="*")
    ky.add_argument("--prune", action="store_true")
    ky.add_argument("--check", action="store_true")
    du = sub.add_parser("dump")
    du.add_argument("--out")

    ip = sub.add_parser("iface").add_subparsers(dest="op", required=True)
    for op in ("add", "set", "rm"):
        p = ip.add_parser(op)
        p.add_argument("host")
        p.add_argument("iface")
        if op == "add":
            p.add_argument("--address", required=True)
            p.add_argument("--port", type=int, required=True)
            p.add_argument("--endpoint", required=True)
            p.add_argument("--disabled", action="store_true")
            p.add_argument("--postup", default="none")
            p.add_argument("--nat-out", default="")
            p.add_argument("--exist-ok", action="store_true")
        if op == "set":
            p.add_argument("--enabled")
            p.add_argument("--endpoint")
            p.add_argument("--postup")
            p.add_argument("--nat-out")

    pp = sub.add_parser("peer").add_subparsers(dest="op", required=True)
    for op in ("add", "set", "rm"):
        p = pp.add_parser(op)
        p.add_argument("host")
        p.add_argument("iface")
        p.add_argument("name")
        if op == "add":
            p.add_argument("--address", default="auto")
            p.add_argument("--allowed", default="")
            p.add_argument("--client-host", default="")
            p.add_argument("--client-iface", default="wg0")
            p.add_argument("--routes", default="")
            p.add_argument("--kind", default="host")
            p.add_argument("--keepalive", type=int, default=25)
            p.add_argument("--public-key", default="")
            p.add_argument("--disabled", action="store_true")
            p.add_argument("--exist-ok", action="store_true")
        if op == "set":
            p.add_argument("--enabled")
            p.add_argument("--allowed")
            p.add_argument("--routes")
            p.add_argument("--keepalive", type=int)

    kp = sub.add_parser("key").add_subparsers(dest="op", required=True)
    p = kp.add_parser("set")
    p.add_argument("host")
    p.add_argument("iface")
    p.add_argument("peer", nargs="?")
    p.add_argument("--public", required=True)
    p.add_argument("--event", default="set")

    a = ap.parse_args()
    if a.cmd == "init":
        db = connect(a.db, create=True)
        db.executescript(SCHEMA)
        db.commit()
        print(f"ok: {a.db}")
        return
    db = connect(a.db)
    if a.cmd == "list":
        print(listing(db))
        return
    if a.cmd == "export":
        print(json.dumps(export(db, a.vault_prefix), indent=1))
        return
    if a.cmd == "keys":
        msg = keys(db, a)
        db.commit()
        print(msg)
        return
    if a.cmd == "dump":
        text = "\n".join(db.iterdump()) + "\n"
        if a.out:
            old = open(a.out).read() if os.path.exists(a.out) else None
            if old == text:
                print(f"ok: {a.out}")
                return
            with open(a.out, "w") as f:
                f.write(text)
            print(f"changed: {a.out}")
        else:
            sys.stdout.write(text)
        return
    fn = {("iface", "add"): iface_add, ("iface", "set"): iface_set, ("iface", "rm"): iface_rm,
          ("peer", "add"): peer_add, ("peer", "set"): peer_set, ("peer", "rm"): peer_rm,
          ("key", "set"): key_set}[(a.cmd, a.op)]
    msg = fn(db, a)
    db.commit()
    print(msg)


if __name__ == "__main__":
    main()
