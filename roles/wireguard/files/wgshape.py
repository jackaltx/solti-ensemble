#!/usr/bin/env python3
"""The shape of a WireGuard config on the host, for apply.yml's syncconf-or-restart choice.

Prints JSON, never a key:
  {"shape": "<sha1>"}                     a managed config (its "# shape:" line)
  {"fields": {address, port, postup, nat_out, sites, routes}}   a config without one (hand-made,
                                          before its first apply); apply.yml hashes these the way
                                          it hashes the layout, so an unchanged shape syncs
  {}                                      no config
Fields: address and port from [Interface]; postup "nat" when a PostUp line has MASQUERADE (its -o
is nat_out), else "none"; sites = peers' AllowedIPs outside the tunnel network (a server's routes
to sites); routes = all peers' AllowedIPs (a client's). Networks as ipaddress writes them.
"""
import ipaddress
import json
import re
import sys


def net(c):
    return str(ipaddress.ip_network(c.strip(), strict=False))


def main(path):
    try:
        text = open(path, encoding="utf-8").read()
    except FileNotFoundError:
        print("{}")
        return
    m = re.search(r"^# shape: (\S+)", text, re.M)
    if m:
        print(json.dumps({"shape": m.group(1)}))
        return
    address, port, postup, nat_out, allowed = "", None, "none", "", []
    section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            section = line.lower()
            continue
        if "=" not in line:
            continue
        k, v = (x.strip() for x in line.split("=", 1))
        k = k.lower()
        if section == "[interface]":
            if k == "address":
                address = v
            elif k == "listenport":
                port = int(v)
            elif k == "postup" and "MASQUERADE" in v:
                postup = "nat"
                o = re.search(r"-o (\S+)", v)
                nat_out = o.group(1) if o else ""
        elif section == "[peer]" and k == "allowedips":
            allowed.append([net(c) for c in v.split(",") if c.strip()])
    try:
        tunnel = ipaddress.ip_interface(address).network
        sites = [c for a in allowed for c in a
                 if not (ipaddress.ip_network(c).version == tunnel.version
                         and ipaddress.ip_network(c).subnet_of(tunnel))]
    except ValueError:
        sites = []
    print(json.dumps({"fields": {"address": address, "port": port, "postup": postup,
                                 "nat_out": nat_out, "sites": sorted(sites),
                                 "routes": sorted(c for a in allowed for c in a)}}))


if __name__ == "__main__":
    main(sys.argv[1])
