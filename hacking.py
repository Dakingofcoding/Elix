"""ELIX hacking system - recon and security ops for YOUR OWN PC and home network.

Every tool here streams output to the HUD hack terminal (hack=True turns on hack mode).
Port scans are restricted to private/loopback addresses: Elix audits your network, not
other people's. The password breach check runs in the HUD (only a 5-char hash prefix
ever leaves the machine).
"""
from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from pc import NO_WINDOW, S, ps, tool


def local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the LAN interface
        return s.getsockname()[0]
    finally:
        s.close()


def _ping(ip: str) -> bool:
    r = subprocess.run(["ping", "-n", "1", "-w", "300", ip], capture_output=True, text=True, creationflags=NO_WINDOW)
    return "TTL=" in r.stdout.upper()


def _name(ip: str) -> str:
    try:
        return socket.gethostbyaddr(ip)[0]
    except Exception:
        return ""


@tool("Scan the user's local network (their /24 subnet) and list connected devices with MAC and hostname.", hack=True)
def scan_network(emit) -> str:
    me = local_ip()
    net = ipaddress.ip_network(me + "/24", strict=False)
    emit(f"> interface {me}  sweeping {net}")
    alive = []
    with ThreadPoolExecutor(96) as pool:
        futs = {pool.submit(_ping, str(h)): str(h) for h in net.hosts()}
        for f in as_completed(futs):
            if f.result():
                alive.append(futs[f])
    arp = subprocess.run(["arp", "-a"], capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    macs = dict(re.findall(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-f-]{17})", arp, re.I))
    ips = sorted(set(alive) | {ip for ip in macs if ipaddress.ip_address(ip) in net and not ip.endswith(".255")},
                 key=lambda x: ipaddress.ip_address(x))
    with ThreadPoolExecutor(32) as pool:
        names = dict(zip(ips, pool.map(_name, ips)))
    for ip in ips:
        tag = " (this PC)" if ip == me else (" (router)" if ip.endswith(".1") else "")
        emit(f"[+] {ip:<15} {macs.get(ip, '--:--:--:--:--:--'):<17} {names.get(ip, '')}{tag}")
    emit(f"> {len(ips)} devices online")
    return f"Sweep complete. {len(ips)} devices are on your network, including this PC."


# ----- identify EVERY device on the user's OWN network by what it IS (read-only recon): ping+ARP to find hosts,
#       SSDP/UPnP for names, port signatures for behaviour, and MAC-vendor hints for brand. This NAMES devices;
#       it never logs into or controls them. "kind" (tv, printer, phone, camera, a brand...) just narrows it. ----
# Text/vendor signals -> canonical device type (checked against SSDP fields, hostname and MAC vendor).
DEVICE_SIGNS = [
    ("TV / streaming", re.compile(
        r"\b(tv|television|telly|smart ?tv|bravia|aquos|webos|tizen|viera|regza|roku|chromecast|chrome ?cast|"
        r"google ?cast|dial-multiscreen|mediarenderer|fire ?tv|android ?tv|apple ?tv|shield|vizio|hisense|tcl)\b", re.I)),
    ("printer", re.compile(r"\b(printer|ipp|officejet|laserjet|ecotank|deskjet|pixma|scanner|brother|epson|canon|"
                           r"kyocera|lexmark)\b", re.I)),
    ("camera", re.compile(r"\b(camera|ipcam|webcam|nvr|hikvision|dahua|wyze|reolink|amcrest|nest ?cam|doorbell|ring)\b", re.I)),
    ("speaker / voice", re.compile(r"\b(speaker|sonos|homepod|echo|alexa|raop|airplay|soundbar|bose|nest ?audio|google ?home)\b", re.I)),
    ("phone / tablet", re.compile(r"\b(iphone|ipad|android|galaxy|pixel|oneplus|xiaomi|redmi|huawei|phone|tablet)\b", re.I)),
    ("router / gateway", re.compile(r"\b(router|gateway|openwrt|fritz|netgear|asus|tp-?link|d-?link|linksys|ubiquiti|"
                                    r"unifi|mikrotik|internetgatewaydevice)\b", re.I)),
    ("NAS / storage", re.compile(r"\b(nas|synology|qnap|readynas|truenas|wd ?my ?cloud|storage)\b", re.I)),
    ("game console", re.compile(r"\b(xbox|playstation|ps[45]|nintendo|switch)\b", re.I)),
    ("smart home / IoT", re.compile(r"\b(esp(32|8266)?|tasmota|shelly|tuya|sonoff|kasa|smart ?(plug|bulb|light)|"
                                    r"thermostat|\bhue\b)\b", re.I)),
    ("PC / laptop", re.compile(r"\b(desktop|laptop|\bpc\b|computer|windows|macbook|imac|workstation)\b", re.I)),
]
# Open port -> (canonical type, service label). Active evidence, works even when SSDP is silent.
SIG_PORTS = {
    9100: ("printer", "RAW-print"), 631: ("printer", "IPP"), 515: ("printer", "LPD"),
    554: ("camera", "RTSP"), 37777: ("camera", "Dahua-cam"),
    8008: ("TV / streaming", "Chromecast"), 8009: ("TV / streaming", "Chromecast"), 8060: ("TV / streaming", "Roku"),
    7000: ("TV / streaming", "AirPlay"), 8001: ("TV / streaming", "Samsung-TV"), 8002: ("TV / streaming", "Samsung-TV"),
    9197: ("TV / streaming", "Samsung-TV"), 3001: ("TV / streaming", "LG-webOS"),
    32400: ("media server", "Plex"), 62078: ("phone / tablet", "iPhone-sync"),
    548: ("NAS / storage", "AFP"), 5001: ("NAS / storage", "NAS-web"),
    445: ("PC / laptop", "SMB"), 3389: ("PC / laptop", "RDP"), 139: ("PC / laptop", "NetBIOS"),
    5357: ("PC / laptop", "WSD"), 22: ("PC / laptop", "SSH"), 53: ("router / gateway", "DNS"),
}
INFO_PORTS = {80: "HTTP", 443: "HTTPS", 23: "Telnet", 1900: "UPnP", 5000: "web", 8080: "HTTP-alt"}  # shown, not classified
PROBE_PORTS = sorted(set(SIG_PORTS) | set(INFO_PORTS))
TYPE_PRIORITY = ["printer", "camera", "TV / streaming", "media server", "phone / tablet",
                 "NAS / storage", "router / gateway", "PC / laptop"]
# MAC OUI (first 3 bytes) -> vendor, a strong brand/name hint when the host has no name.
MAC_VENDORS = {
    "b827eb": "Raspberry Pi", "dca632": "Raspberry Pi", "e45f01": "Raspberry Pi", "2ccf67": "Raspberry Pi",
    "f0d1a9": "Apple", "a85c2c": "Apple", "3c0754": "Apple", "001451": "Apple", "d0817a": "Apple",
    "f4f5e8": "Google", "1027f5": "Google", "54605f": "Google", "d0e782": "Google",
    "fc65de": "Amazon", "68543e": "Amazon", "44650d": "Amazon", "0c47c9": "Amazon",
    "d83134": "Roku", "b0a737": "Roku", "cc6da0": "Roku", "acc18b": "Roku",
    "8425db": "Samsung", "5001bb": "Samsung", "e4f042": "Samsung", "001632": "Samsung",
    "a0cec8": "LG", "b81db4": "Sony", "ac9b0a": "Sony",
    "2462ab": "Espressif/IoT", "ecfabc": "Espressif/IoT", "a020a6": "Espressif/IoT", "240ac4": "Espressif/IoT",
    "50c7bf": "TP-Link", "a842a1": "TP-Link", "fcecda": "Ubiquiti", "7483c2": "Ubiquiti",
    "001788": "Philips Hue", "000ce5": "Hikvision",
}


def _vendor(mac: str) -> str:
    return MAC_VENDORS.get(re.sub(r"[^0-9a-f]", "", (mac or "").lower())[:6], "")


def _device_type(text: str, vendor: str, ports: list) -> str:
    blob = f"{text} {vendor}"
    for label, rx in DEVICE_SIGNS:
        if rx.search(blob):
            return label
    types = {SIG_PORTS[p][0] for p in ports if p in SIG_PORTS}
    for t in TYPE_PRIORITY:
        if t in types:
            return t
    return "network device"


def _ssdp(timeout: float = 3.0) -> dict:
    """Broadcast an SSDP M-SEARCH on the LAN and collect responders: {ip: {st,location,server}}."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
           'MAN: "ssdp:discover"\r\nMX: 2\r\nST: ssdp:all\r\n\r\n').encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    try:  # send multicast out the LAN interface, not a VPN/virtual one
        lan = local_ip()
        s.bind((lan, 0))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan))
    except OSError:
        pass
    s.settimeout(timeout)
    found: dict = {}
    try:
        for _ in range(2):
            s.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, addr = s.recvfrom(65535)
            except socket.timeout:
                break
            txt = data.decode("utf-8", "replace")
            d = found.setdefault(addr[0], {"st": set(), "location": "", "server": ""})
            if m := re.search(r"(?im)^ST:\s*(.+)$", txt):
                d["st"].add(m.group(1).strip())
            if m := re.search(r"(?im)^LOCATION:\s*(.+)$", txt):
                d["location"] = m.group(1).strip()
            if m := re.search(r"(?im)^SERVER:\s*(.+)$", txt):
                d["server"] = m.group(1).strip()
    finally:
        s.close()
    return found


def _describe(url: str) -> str:
    """Fetch a UPnP device-description XML and return its human-readable fields."""
    try:
        xml = httpx.get(url, timeout=3).text
    except Exception:
        return ""
    out = []
    for tag in ("friendlyName", "modelName", "modelDescription", "manufacturer", "deviceType"):
        if m := re.search(rf"<{tag}>(.*?)</{tag}>", xml, re.I | re.S):
            out.append(re.sub(r"\s+", " ", m.group(1)).strip())
    return " ".join(dict.fromkeys(filter(None, out)))


def _classify(blob: str) -> str:
    for label, rx in DEVICE_SIGNS:
        if rx.search(blob):
            return label
    return "network device"


@tool("Identify EVERY device on the user's OWN network by what it IS - PCs/laptops, phones/tablets, TVs & "
      "streaming sticks, printers, cameras, speakers, routers, NAS, consoles and IoT - using ping+ARP discovery, "
      "SSDP/UPnP, port signatures and MAC-vendor hints. Optional 'kind' narrows it (e.g. 'tv', 'printer', "
      "'camera', 'phone', or a brand like 'apple'). Read-only recon: it names devices, never logs into them.",
      {"kind": S}, hack=True)
def find_device(emit, kind: str = "") -> str:
    from collections import Counter
    k = (kind or "").strip().lower()
    want = _classify(k) if k else ""
    if want == "network device":
        want = ""   # a generic word like "devices" / "everything" -> just list them all
    emit(f"> network recon on your subnet{(' - hunting for a ' + k) if want else ''}")
    me = local_ip()
    net = ipaddress.ip_network(me + "/24", strict=False)
    # 1) live hosts: ICMP sweep + ARP cache
    hosts = [str(h) for h in net.hosts()]
    with ThreadPoolExecutor(96) as pool:
        alive = {ip for ip, ok in zip(hosts, pool.map(_ping, hosts)) if ok}
    arp = subprocess.run(["arp", "-a"], capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    macs = dict(re.findall(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-f-]{17})", arp, re.I))
    ips = sorted(alive | {me} | {ip for ip in macs if ipaddress.ip_address(ip) in net and not ip.endswith(".255")},
                 key=lambda x: ipaddress.ip_address(x))
    emit(f"> {len(ips)} hosts up; fingerprinting services + UPnP...")
    # 2) SSDP/UPnP names and types
    responders = _ssdp()
    with ThreadPoolExecutor(16) as pool:
        descs = {ip: f.result() for ip, f in
                 {ip: pool.submit(_describe, info["location"]) for ip, info in responders.items() if info["location"]}.items()}

    # 3) signature-port probe per host
    def probe(ip):
        hits = []
        for p in PROBE_PORTS:
            with socket.socket() as s:
                s.settimeout(0.4)
                if s.connect_ex((ip, p)) == 0:
                    hits.append(p)
        return ip, hits

    with ThreadPoolExecutor(64) as pool:
        portmap = dict(pool.map(probe, ips))
    with ThreadPoolExecutor(32) as pool:   # reverse-DNS in parallel (serial lookups are very slow)
        names = dict(zip(ips, pool.map(_name, ips)))
    # 4) classify each host
    rows = []
    for ip in ips:
        vendor = _vendor(macs.get(ip, ""))
        host = names.get(ip, "")
        ssdp_blob = (" ".join(responders.get(ip, {}).get("st", [])) + " "
                     + responders.get(ip, {}).get("server", "") + " " + descs.get(ip, ""))
        ports = portmap.get(ip, [])
        if ip == me:
            label = "this PC"
        else:
            label = _device_type(f"{host} {ssdp_blob}", vendor, ports)
            if label == "network device" and (ip.endswith(".1") or ip.endswith(".254")):
                label = "router / gateway"
        name = (descs.get(ip, "").split("  ")[0] or host or vendor or "")
        svc = ", ".join(dict.fromkeys([SIG_PORTS[p][1] for p in ports if p in SIG_PORTS]
                                      + [INFO_PORTS[p] for p in ports if p in INFO_PORTS]))[:60]
        why = " / ".join(filter(None, [vendor if vendor and vendor not in name else "", svc])) or "ping/ARP"
        rows.append((ip, label, name, why))
    # 5) report
    matches = rows if not want else [r for r in rows if r[1] == want]
    for ip, label, name, why in rows:
        tag = " (this PC)" if ip == me else (" (router)" if ip.endswith((".1", ".254")) else "")
        star = "  <<<" if want and (ip, label, name, why) in matches else ""
        emit(f"[{label:<16}] {ip:<15} {(name or '(no name)'):<22} {why}{tag}{star}")
    emit(f"> {len(rows)} devices identified" + (f"; {len(matches)} match '{k}'" if want else ""))
    if want and not matches:
        return (f"I identified {len(rows)} devices but none look like a {k}, sir. It may be powered off, or on a "
                f"network (like a phone hotspot or guest Wi-Fi) that blocks device-to-device discovery.")
    if want and matches:
        first = matches[0]
        more = f", and {len(matches) - 1} more" if len(matches) > 1 else ""
        return f"Found it, sir: {first[2] or first[1]} at {first[0]} - {first[3]}{more}."
    cats = Counter(r[1] for r in rows)
    return (f"I identified {len(rows)} devices on your network, sir: "
            + ", ".join(f"{n} {c}" for c, n in cats.most_common()) + ".")


PORTS = {21: "FTP", 22: "SSH", 23: "Telnet", 25: "SMTP", 53: "DNS", 80: "HTTP", 110: "POP3", 135: "RPC",
         139: "NetBIOS", 143: "IMAP", 443: "HTTPS", 445: "SMB", 548: "AFP", 554: "RTSP", 631: "IPP printer",
         1433: "MSSQL", 1900: "UPnP", 3000: "dev server", 3306: "MySQL", 3389: "Remote Desktop", 5000: "UPnP/dev",
         5357: "WSD", 5432: "PostgreSQL", 5900: "VNC", 6379: "Redis", 7680: "Delivery Opt.", 8008: "Chromecast",
         8009: "Chromecast", 8080: "HTTP alt", 8443: "HTTPS alt", 8777: "Elix", 9100: "printer", 27017: "MongoDB",
         32400: "Plex", 49152: "UPnP", 62078: "iPhone sync"}
RISKY = {21, 23, 445, 3389, 5900, 1433, 3306, 6379, 27017}


@tool("Port-scan a device on the user's OWN network (private IP, hostname on the LAN, or 'this pc'). "
      "Refuses public internet addresses.", {"target": S}, ("target",), hack=True)
def port_scan(emit, target: str = "this pc") -> str:
    t = target.strip().lower()
    host = "127.0.0.1" if t in ("", "this pc", "my pc", "me", "localhost", "this computer") else target.strip()
    ip = socket.gethostbyname(host)
    addr = ipaddress.ip_address(ip)
    if not (addr.is_private or addr.is_loopback):
        emit(f"! {ip} is a public address - out of scope")
        return "That address is outside your network. I only scan devices you own."
    emit(f"> scanning {len(PORTS)} common ports on {ip}")

    def probe(port):
        with socket.socket() as s:
            s.settimeout(0.5)
            return port if s.connect_ex((ip, port)) == 0 else None

    with ThreadPoolExecutor(64) as pool:
        open_ports = sorted(p for p in pool.map(probe, PORTS) if p)
    for p in open_ports:
        emit(f"[OPEN] {p:<6} {PORTS[p]}{'   <-- review this' if p in RISKY else ''}")
    risky = [PORTS[p] for p in open_ports if p in RISKY]
    emit(f"> {len(open_ports)} open")
    tail = f" Worth reviewing: {', '.join(risky)}." if risky else " Nothing alarming."
    return f"{ip} has {len(open_ports)} open ports." + tail


@tool("Show live internet connections from this PC grouped by program, and listening ports.", hack=True)
def connections(emit) -> str:
    import psutil

    est, listen, by = 0, 0, {}
    for c in psutil.net_connections(kind="inet"):
        if c.status == "LISTEN":
            listen += 1
        elif c.status == "ESTABLISHED" and c.raddr:
            est += 1
            try:
                name = psutil.Process(c.pid).name() if c.pid else "system"
            except Exception:
                name = "?"
            by.setdefault(name, set()).add(f"{c.raddr.ip}:{c.raddr.port}")
    for name, remotes in sorted(by.items(), key=lambda kv: -len(kv[1])):
        emit(f"[{name}] {len(remotes)} -> " + ", ".join(sorted(remotes)[:6]))
    emit(f"> {est} established, {listen} listening")
    top = ", ".join(f"{n} with {len(r)}" for n, r in sorted(by.items(), key=lambda kv: -len(kv[1]))[:4])
    return f"{est} active connections and {listen} listening ports. Busiest: {top}."


@tool("Run a security audit of this PC: firewall, antivirus, UAC, remote desktop, risky listening ports, startup programs.", hack=True)
def security_audit(emit) -> str:
    import psutil

    issues = []
    fw = subprocess.run(["netsh", "advfirewall", "show", "allprofiles", "state"], capture_output=True, text=True,
                        creationflags=NO_WINDOW).stdout
    states = re.findall(r"State\s+(\w+)", fw)
    emit(f"[firewall] profiles: {', '.join(states) or 'unknown'}")
    if any(s.upper() == "OFF" for s in states):
        issues.append("a firewall profile is off")
    try:
        mp = json.loads(ps("Get-MpComputerStatus | Select AntivirusEnabled,RealTimeProtectionEnabled,AntivirusSignatureAge | ConvertTo-Json"))
        emit(f"[defender] antivirus={mp['AntivirusEnabled']} realtime={mp['RealTimeProtectionEnabled']} signatures={mp['AntivirusSignatureAge']}d old")
        if not mp["RealTimeProtectionEnabled"]:
            issues.append("real-time protection is off")
        if (mp["AntivirusSignatureAge"] or 0) > 7:
            issues.append("virus definitions are over a week old")
    except Exception:
        emit("[defender] status unavailable (third-party antivirus?)")
    uac = ps("(Get-ItemProperty HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System).EnableLUA")
    emit(f"[uac] {'on' if uac.strip() == '1' else 'OFF'}")
    if uac.strip() == "0":
        issues.append("UAC is disabled")
    rdp = ps("(Get-ItemProperty 'HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server').fDenyTSConnections")
    emit(f"[remote desktop] {'disabled' if rdp.strip() == '1' else 'ENABLED'}")
    if rdp.strip() == "0":
        issues.append("remote desktop is enabled")
    listening = sorted({c.laddr.port for c in psutil.net_connections(kind="inet") if c.status == "LISTEN"})
    exposed = [p for p in listening if p in RISKY]
    emit(f"[ports] {len(listening)} listening; risky: {exposed or 'none'}")
    if exposed:
        issues.append(f"risky ports open: {', '.join(PORTS[p] for p in exposed)}")
    try:
        items = json.loads(ps("Get-CimInstance Win32_StartupCommand | Select Name,Command | ConvertTo-Json") or "[]")
        items = items if isinstance(items, list) else [items]
        for it in items:
            emit(f"[startup] {it['Name']}")
    except Exception:
        items = []
    emit(f"> audit complete: {len(issues)} issue(s)")
    if not issues:
        return f"Audit complete. Firewall up, protection active, nothing exposed. {len(items)} programs launch at startup."
    return f"Audit complete with {len(issues)} findings: " + "; ".join(issues) + "."


@tool("Traceroute to a host or website, showing each network hop.", {"host": S}, ("host",), hack=True)
def traceroute(emit, host: str) -> str:
    p = subprocess.Popen(["tracert", "-d", "-h", "20", "-w", "600", host], stdout=subprocess.PIPE, text=True, creationflags=NO_WINDOW)
    hops = 0
    for line in p.stdout:
        line = line.rstrip()
        if line:
            emit(line)
            if re.match(r"\s*\d+\s", line):
                hops += 1
    p.wait()
    return f"Trace to {host} complete: {hops} hops."


@tool("DNS lookup for a domain (IPv4/IPv6 addresses and reverse names).", {"host": S}, ("host",), hack=True)
def dns_lookup(emit, host: str) -> str:
    ips = sorted({ai[4][0] for ai in socket.getaddrinfo(host, None)})
    for ip in ips:
        emit(f"[A] {ip}  {_name(ip)}")
    return f"{host} resolves to {len(ips)} addresses, starting with {ips[0]}." if ips else f"{host} doesn't resolve."


def _wifi_profiles() -> list[str]:
    """Wi-Fi networks saved on this PC. Works without Location permission."""
    out = subprocess.run(["netsh", "wlan", "show", "profiles"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", creationflags=NO_WINDOW).stdout or ""
    return [m.strip() for m in re.findall(r"All User Profile\s*:\s*(.+)", out)]


def _wifi_connected() -> str:
    """Name of the network this PC is on now, read without needing Location permission."""
    try:
        name = ps("(Get-NetConnectionProfile -ErrorAction SilentlyContinue | "
                  "Where-Object { $_.InterfaceAlias -like '*Wi-Fi*' -or $_.InterfaceAlias -like '*Wireless*' } | "
                  "Select-Object -First 1 -ExpandProperty Name)").strip()
        return name
    except Exception:
        return ""


@tool("Scan Wi-Fi: live nearby networks (name, signal, security, band), plus the networks saved on this PC and the "
      "one it's connected to now. If Windows blocks the live scan (Location Services off), Elix says so and how to "
      "switch it on. Reads broadcast networks only - it never joins, probes or cracks anything.", hack=True)
def wifi_scan(emit) -> str:
    raw = subprocess.run(["netsh", "wlan", "show", "networks", "mode=bssid"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", creationflags=NO_WINDOW).stdout or ""
    nets = []
    for block in re.split(r"\n(?=SSID \d+)", raw):
        ssid = re.search(r"SSID \d+ : (.*)", block)
        if not ssid:
            continue
        sig = re.search(r"Signal\s*: (\d+)%", block)
        auth = re.search(r"Authentication\s*: (.*)", block)
        band = re.search(r"Band\s*: (.*)", block)
        nets.append((int(sig.group(1)) if sig else 0, ssid.group(1).strip() or "<hidden>",
                     (auth.group(1).strip() if auth else "?"), (band.group(1).strip() if band else "")))
    blocked = not nets and ("location" in raw.lower() or "requires elevation" in raw.lower())
    if nets:
        emit(f"> {len(nets)} networks in range:")
        for sig, name, auth, band in sorted(nets, reverse=True):
            tag = "   <-- OPEN" if auth.lower() == "open" else ""
            emit(f"[{sig:>3}%] {name:<26} {auth:<18}{band}{tag}")
    elif blocked:
        emit("! live scan blocked by Windows - Location Services is OFF")
        emit("  Settings > Privacy & security > Location  ->  turn it on")
        emit("  (say 'fix wifi' and I'll open that page for you)")
    conn = _wifi_connected()
    if conn:
        emit(f"> connected to: {conn}")
    saved = _wifi_profiles()
    if saved:
        emit(f"> {len(saved)} networks saved on this PC:")
        for p in saved[:50]:
            emit(f"[saved] {p}{'   (connected now)' if p == conn else ''}")
    if nets:
        strongest = sorted(nets, reverse=True)[0][1]
        open_n = sum(1 for n in nets if n[2].lower() == "open")
        return (f"{len(nets)} networks in range, sir. Strongest is {strongest}."
                + (f" {open_n} are unsecured." if open_n else "")
                + (f" You're on {conn}." if conn else ""))
    if blocked:
        return (f"The live scan is blocked, sir - Windows needs Location Services on before it will scan Wi-Fi. "
                f"Say 'fix wifi' and I'll open the setting. For now I can see {len(saved)} saved networks"
                + (f", and you're on {conn}." if conn else "."))
    return (f"No networks in range, sir. Wi-Fi may be off or this PC is wired."
            + (f" You're on {conn}." if conn else "")
            + (f" {len(saved)} networks are saved on this PC." if saved else ""))


@tool("Open what the Wi-Fi scanner needs: Windows Location settings. Windows requires Location Services ON before "
      "it will scan nearby Wi-Fi networks. Elix opens the page; you flip the switch, then scan again.", hack=True)
def fix_wifi(emit) -> str:
    emit("> opening Settings > Privacy & security > Location")
    try:
        subprocess.Popen(["cmd", "/c", "start", "", "ms-settings:privacy-location"], creationflags=NO_WINDOW)
    except Exception as e:
        emit(f"! couldn't open settings: {e}")
        return ("I couldn't open the page, sir. Open Settings > Privacy & security > Location and turn on "
                "'Location services'.")
    emit("  turn ON 'Location services', then say 'wifi scan' again")
    return ("Opened the Location page, sir. Turn on 'Location services' (and let desktop apps use it), then say "
            "'wifi scan' and I'll see every network around you.")


@tool("Show this network's public IP address and approximate location.", hack=True)
def public_ip(emit) -> str:
    data = httpx.get("https://ipinfo.io/json", timeout=6).json()
    for k in ("ip", "city", "region", "country", "org"):
        emit(f"[{k}] {data.get(k, '')}")
    return f"Your public address is {data.get('ip')}, appearing from {data.get('city')}, {data.get('country')}."


@tool("Run a Microsoft Defender quick virus scan (takes a few minutes).", hack=True)
def virus_scan(emit) -> str:
    emit("> Defender quick scan started")
    ps("Start-MpScan -ScanType QuickScan", timeout=1800)
    threats = ps("(Get-MpThreatDetection | Measure-Object).Count").strip() or "0"
    emit(f"> scan finished; threat detections on record: {threats}")
    return "Quick scan complete. " + ("No threats on record." if threats == "0" else f"{threats} detections on record, check Windows Security.")


# ------------------------------------------------------------------ intrusion defence ("fight hackers", for real)
# What this REALLY does, honestly: it finds suspicious connections/attempts to THIS PC and can block an attacker's
# IP at the firewall ("kick them out"). It CANNOT find a person's real location (an IP only gives the ISP's city,
# not a home address) and it CANNOT contact the police - no software can. It shows the attacker's IP and ISP region
# so the user can block them or report them to their ISP / the authorities themselves.
def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run_elevated(inner_ps: str) -> None:
    """Run a PowerShell snippet elevated (one UAC prompt). Used for firewall changes, which need admin."""
    ps(f"Start-Process powershell -Verb RunAs -WindowStyle Hidden -ArgumentList '-NoProfile','-Command','{inner_ps}'")


@tool("Hunt for intruders on THIS PC: live external connections, exposed remote-access ports (RDP/SMB/VNC) and "
      "recent failed sign-in attempts. Flags suspicious remote IPs with their ISP's country/city (that is the ISP "
      "region, NOT a person's address) so the user can block them. Read-only - it does not contact anyone.", hack=True)
def watch_intruders(emit) -> str:
    import psutil
    from collections import defaultdict

    emit("> hunting intruders: live connections + sign-in logs")
    suspects: dict = {}
    ext = defaultdict(set)
    exposed = set()
    for c in psutil.net_connections(kind="inet"):
        if c.status == "LISTEN" and c.laddr and c.laddr.ip in ("0.0.0.0", "::") and c.laddr.port in RISKY:
            exposed.add(c.laddr.port)
        if c.status == "ESTABLISHED" and c.raddr:
            try:
                addr = ipaddress.ip_address(c.raddr.ip)
            except ValueError:
                continue
            if addr.is_private or addr.is_loopback:
                continue
            try:
                proc = psutil.Process(c.pid).name() if c.pid else "system"
            except Exception:
                proc = "?"
            ext[c.raddr.ip].add(f"{proc}:{c.laddr.port}")
            if c.laddr.port in RISKY:
                suspects.setdefault(c.raddr.ip, []).append(f"connected to your {PORTS.get(c.laddr.port, c.laddr.port)}")
    try:
        fails = ps('(Get-WinEvent -FilterHashtable @{LogName="Security";Id=4625;StartTime=(Get-Date).AddDays(-1)} '
                   '-ErrorAction Stop | Measure-Object).Count', timeout=25)
        if fails.strip().isdigit() and int(fails) > 0:
            emit(f"[logins] {fails.strip()} failed sign-in attempts in the last 24h")
    except Exception:
        emit("[logins] failed-login log needs admin; skipped")
    for rip, who in sorted(ext.items()):
        emit(f"[conn] {rip:<15} <- {', '.join(sorted(who)[:4])}")
    if exposed:
        emit(f"[exposed] remote-access ports open to the network: {', '.join(PORTS.get(p, str(p)) for p in sorted(exposed))}")
    for rip in list(suspects):
        try:
            d = httpx.get(f"https://ipinfo.io/{rip}/json", timeout=5).json()
            where = ", ".join(filter(None, [d.get("city"), d.get("country")]))
            suspects[rip].append(f"ISP region {where} {d.get('org', '')}".strip())
        except Exception:
            pass
        emit(f"[!] {rip}  {'; '.join(suspects[rip])}")
    emit(f"> sweep done: {len(ext)} external connections, {len(suspects)} flagged")
    if suspects:
        first = next(iter(suspects))
        return (f"I flagged {len(suspects)} suspicious connection(s), sir: {', '.join(suspects)}. That ISP region is "
                f"the attacker's provider, not a home address, and I can't call the police - but say 'block {first}' "
                f"and I'll firewall them off this PC.")
    extra = (f" One caution: remote-access ports are exposed ({', '.join(PORTS.get(p, str(p)) for p in sorted(exposed))}) "
             "- worth closing.") if exposed else ""
    base = f"{len(ext)} external connections, all normal-looking." if ext else "no unexpected external connections."
    return f"No intruders detected, sir - {base}{extra}"


@tool("Block an attacker's IP on THIS PC with a Windows Firewall rule, inbound and outbound - kicks them out. "
      "Needs an administrator (UAC) approval.", {"ip": S}, ("ip",), dangerous=True, hack=True,
      confirm=lambda a: f"block ALL traffic to and from {a.get('ip')} with a Windows Firewall rule")
def block_ip(emit, ip: str) -> str:
    ip = (ip or "").strip()
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return f"{ip!r} isn't a valid IP address, sir."
    if addr.is_loopback:
        return "That's this machine's own loopback, sir - blocking it would be self-sabotage."
    rin, rout = f"ELIX-block-{ip}-in", f"ELIX-block-{ip}-out"
    inner = (f"netsh advfirewall firewall add rule name={rin} dir=in action=block remoteip={ip}; "
             f"netsh advfirewall firewall add rule name={rout} dir=out action=block remoteip={ip}")
    emit(f"$ firewall: block {ip} (inbound + outbound)")
    if _is_admin():
        emit(ps(inner)[:400])
        return f"Done, sir. {ip} is blocked at the firewall, in and out - they're locked out."
    _run_elevated(inner)
    return f"I've asked Windows to block {ip}, sir. Approve the admin prompt and they're cut off, in and out."


@tool("Remove a firewall block Elix placed on an IP (undo block_ip). Needs administrator (UAC) approval.",
      {"ip": S}, ("ip",), hack=True)
def unblock_ip(emit, ip: str) -> str:
    ip = (ip or "").strip()
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return f"{ip!r} isn't a valid IP address, sir."
    inner = (f"netsh advfirewall firewall delete rule name=ELIX-block-{ip}-in; "
             f"netsh advfirewall firewall delete rule name=ELIX-block-{ip}-out")
    emit(f"$ firewall: unblock {ip}")
    if _is_admin():
        emit(ps(inner)[:400])
        return f"Unblocked {ip}, sir - traffic to and from them is allowed again."
    _run_elevated(inner)
    return f"I've asked Windows to unblock {ip}, sir. Approve the admin prompt to lift it."


# ------------------------------------------------------------------ firewall hardening (defensive, THIS PC only)
# Named rules Elix adds, so hardening is idempotent (re-adding replaces) and fully reversible (soften deletes these).
_HARDEN_RULES = {
    "ELIX-harden-SMB": ("TCP", "445"),
    "ELIX-harden-NetBIOS-TCP": ("TCP", "137-139"),
    "ELIX-harden-NetBIOS-UDP": ("UDP", "137-139"),
    "ELIX-harden-RDP": ("TCP", "3389"),
}


def _harden_cmds() -> str:
    # NB: the policy value is single-quoted so PowerShell doesn't split "blockinbound,allowoutbound" into an array.
    cmds = ["netsh advfirewall set allprofiles state on",
            "netsh advfirewall set allprofiles firewallpolicy 'blockinbound,allowoutbound'",
            "netsh advfirewall set allprofiles logging droppedconnections enable"]
    for name, (proto, port) in _HARDEN_RULES.items():
        cmds.append(f"netsh advfirewall firewall delete rule name={name}")  # drop any old copy first = idempotent
        cmds.append(f"netsh advfirewall firewall add rule name={name} dir=in action=block protocol={proto} localport={port}")
    return "; ".join(cmds)


def _soften_cmds() -> str:
    cmds = ["netsh advfirewall set allprofiles firewallpolicy 'allowinbound,allowoutbound'"]
    cmds += [f"netsh advfirewall firewall delete rule name={name}" for name in _HARDEN_RULES]
    return "; ".join(cmds)


def _firewall_apply(inner: str) -> tuple[bool, str]:
    """Apply firewall changes. If admin, run now and return netsh output. If not, raise ONE UAC prompt the user
    approves (ShellExecuteW runas); returns (launched, '') or (False, 'cancelled') if they decline it."""
    if _is_admin():
        try:
            return True, ps(inner, timeout=60)
        except Exception as e:
            return False, str(e)
    params = '-NoProfile -ExecutionPolicy Bypass -Command "' + inner + '"'
    try:
        rc = int(ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", params, None, 1))
    except Exception as e:
        return False, str(e)
    return (rc > 32, "" if rc > 32 else "cancelled")   # ShellExecuteW: >32 = launched; <=32 (e.g. 5) = UAC declined


def _profile_states(out: str) -> dict:
    res = {}
    for prof in ("Domain", "Private", "Public"):
        m = re.search(rf"{prof} Profile Settings:(.*?)(?=\n\s*\w+ Profile Settings:|\Z)", out, re.S)
        sec = m.group(1) if m else ""
        state = re.search(r"State\s+(\w+)", sec)
        pol = re.search(r"Firewall Policy\s+([\w,]+)", sec)
        res[prof] = (state.group(1) if state else "?", pol.group(1) if pol else "?")
    return res


def _rule_present(name: str) -> bool:
    out = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", "name=" + name],
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         creationflags=NO_WINDOW).stdout or ""
    return "No rules match" not in out and "Rule Name" in out


@tool("Show this PC's Windows Firewall state: each profile on/off, the default inbound action, and whether the risky "
      "ports SMB, NetBIOS and RDP are blocked. Read-only, needs no admin.", hack=True)
def firewall_status(emit) -> str:
    out = subprocess.run(["netsh", "advfirewall", "show", "allprofiles"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", creationflags=NO_WINDOW).stdout or ""
    profs = _profile_states(out)
    for prof, (state, pol) in profs.items():
        emit(f"[{prof:<8}] firewall {state:<4} default: {pol}")
    rules = {name: _rule_present(name) for name in _HARDEN_RULES}
    for name, present in rules.items():
        emit(f"[rule] {name:<24} {'present' if present else 'missing'}")
    states = [s for s, _ in profs.values()]
    all_on = bool(states) and all(s.upper() == "ON" for s in states)
    block_default = all("BLOCKINBOUND" in p.upper() for _, p in profs.values()) if profs else False
    blocked = sum(rules.values())
    emit(f"> firewall {'ON everywhere' if all_on else 'has a profile OFF'}; {blocked}/{len(rules)} hardening rules present")
    return (f"The firewall is {'on for all three profiles' if all_on else 'off on at least one profile'}, sir. "
            f"Default inbound is {'blocked' if block_default else 'allowed'}, and "
            f"{blocked} of {len(rules)} hardening rules for SMB, NetBIOS and remote desktop are in place.")


@tool("Harden this PC's Windows Firewall: turn it on for all profiles, block inbound by default (outbound stays "
      "allowed), log dropped packets, and block the risky inbound ports SMB 445, NetBIOS 137-139 and RDP 3389. "
      "Needs an administrator (UAC) approval. Fully reversible with the softening tool.", dangerous=True, hack=True,
      confirm=lambda a: ("Harden Windows Firewall on THIS PC: turn it ON for Domain, Private and Public, set the "
                         "default inbound action to BLOCK (outbound stays allowed), enable dropped-packet logging, "
                         "and add inbound block rules for SMB 445, NetBIOS 137-139 and RDP 3389"))
def harden_firewall(emit) -> str:
    emit("$ firewall: hardening all profiles (block inbound by default; close SMB, NetBIOS, RDP)")
    ok, out = _firewall_apply(_harden_cmds())
    if not ok:
        return (f"I couldn't harden the firewall, sir - it needs an administrator, and the approval was declined, so "
                f"nothing was changed. Approve the prompt next time, or run me from an admin account.")
    if _is_admin():
        emit(out[:600])
        return ("Done, sir. The firewall is on for every profile, inbound is blocked by default, dropped packets are "
                "logged, and SMB, NetBIOS and remote desktop are now blocked from the network.")
    return ("I've asked Windows to harden the firewall, sir - approve the administrator prompt and it's set: inbound "
            "blocked by default, with SMB, NetBIOS and remote desktop shut off from the network.")


@tool("Undo Elix's firewall hardening: restore the default inbound action to allow and remove the SMB, NetBIOS and "
      "RDP block rules Elix added (the firewall stays on). Needs an administrator (UAC) approval.",
      dangerous=True, hack=True,
      confirm=lambda a: ("Reverse the firewall hardening on THIS PC: set the default inbound action back to ALLOW and "
                         "delete the SMB, NetBIOS and RDP block rules Elix added. The firewall itself stays ON"))
def soften_firewall(emit) -> str:
    emit("$ firewall: reverting hardening (default inbound back to allow; removing Elix's block rules)")
    ok, out = _firewall_apply(_soften_cmds())
    if not ok:
        return ("I couldn't undo the hardening, sir - it needs an administrator and the approval was declined, so "
                "nothing was changed.")
    if _is_admin():
        emit(out[:600])
        return ("Done, sir. Inbound is allowed by default again and my SMB, NetBIOS and RDP block rules are removed. "
                "The firewall is still on.")
    return ("I've asked Windows to undo the hardening, sir - approve the administrator prompt and the inbound default "
            "goes back to allow with my block rules removed, firewall still on.")


def _desktop() -> Path:
    for p in (Path(os.environ.get("OneDrive", "")) / "Desktop", Path.home() / "OneDrive" / "Desktop",
              Path.home() / "Desktop"):
        if p.is_dir():
            return p
    return Path(__file__).resolve().parent


@tool("Compile a security incident report - attacker IP, ISP region, live connections, exposed remote-access ports "
      "and recent failed sign-ins - into a timestamped text file on the Desktop that the user can give to their ISP "
      "or the police. Optional 'ip' focuses it on one attacker. Elix writes the file; it does NOT contact anyone.",
      {"ip": S}, hack=True)
def incident_report(emit, ip: str = "") -> str:
    import psutil
    from collections import defaultdict

    ip = (ip or "").strip()
    emit("> compiling security incident report")
    lines = ["ELIX SECURITY INCIDENT REPORT",
             f"Generated : {time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"This PC   : {socket.gethostname()}  ({local_ip()})"]
    try:
        pub = httpx.get("https://ipinfo.io/json", timeout=6).json()
        lines.append(f"Public IP : {pub.get('ip')}   ISP {pub.get('org', '')}   region {pub.get('city', '')}, {pub.get('country', '')}")
    except Exception:
        pass
    ext, exposed = defaultdict(set), set()
    for c in psutil.net_connections(kind="inet"):
        if c.status == "LISTEN" and c.laddr and c.laddr.ip in ("0.0.0.0", "::") and c.laddr.port in RISKY:
            exposed.add(c.laddr.port)
        if c.status == "ESTABLISHED" and c.raddr:
            try:
                addr = ipaddress.ip_address(c.raddr.ip)
            except ValueError:
                continue
            if addr.is_private or addr.is_loopback:
                continue
            try:
                proc = psutil.Process(c.pid).name() if c.pid else "system"
            except Exception:
                proc = "?"
            ext[c.raddr.ip].add(f"{proc}:{c.laddr.port}")
    if ip:
        lines += ["", f"ATTACKER IP : {ip}"]
        try:
            d = httpx.get(f"https://ipinfo.io/{ip}/json", timeout=6).json()
            lines.append(f"  ISP region (NOT a home address): {d.get('city', '')}, {d.get('country', '')}  {d.get('org', '')}")
        except Exception:
            pass
        if ip in ext:
            lines.append(f"  Observed connections: {', '.join(sorted(ext[ip]))}")
    lines += ["", "EXTERNAL CONNECTIONS (snapshot):"]
    lines += [f"  {rip:<15} <- {', '.join(sorted(who)[:6])}" for rip, who in sorted(ext.items())] or ["  (none)"]
    lines += ["", "EXPOSED REMOTE-ACCESS PORTS:",
              "  " + (", ".join(PORTS.get(p, str(p)) for p in sorted(exposed)) or "none")]
    lines += ["", "FAILED SIGN-IN ATTEMPTS (last 24h, Security event 4625):"]
    try:
        raw = ps("Get-WinEvent -FilterHashtable @{LogName='Security';Id=4625;StartTime=(Get-Date).AddDays(-1)} "
                 "-ErrorAction Stop | ForEach-Object { $_.Properties[19].Value } | Where-Object { $_ } | "
                 "Group-Object | Sort-Object Count -Descending | Select-Object -First 10 | "
                 "ForEach-Object { \"$($_.Count)  $($_.Name)\" }", timeout=30)
        rows = [ln for ln in raw.splitlines() if re.match(r"^\s*\d+\s+\S", ln)]
        lines += (["  count  source-IP:"] + ["    " + ln.strip() for ln in rows]) if rows \
            else ["  (none found, or needs administrator to read the Security log)"]
    except Exception:
        lines.append("  (needs administrator to read the Security log)")
    lines += ["", "NOTE: IP geolocation shows the ISP's region, not a person's home address. Give this report to your",
              "ISP's abuse desk or local police - Elix cannot contact them for you."]
    text = "\n".join(lines)
    for ln in lines[:14]:
        emit(ln)
    path = _desktop() / f"Elix-incident-{time.strftime('%Y%m%d-%H%M%S')}.txt"
    try:
        path.write_text(text, encoding="utf-8")
    except Exception as e:
        return f"I compiled the report but couldn't save it, sir: {e}"
    emit(f"> saved {path}")
    return (f"Incident report saved to your Desktop as {path.name}, sir - {len(ext)} external connections"
            + (f", focused on {ip}" if ip else "") + ". Give it to your ISP or the police; I can't contact them myself.")
