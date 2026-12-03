# DNS failure

**Symptom:** users report "the website is down" while `ping 10.1.20.10` works;
`curl http://www.lab.internal/` fails with "Could not resolve host".
The DNS server is dnsmasq on lon-srv1 (10.1.20.10), handed out by DHCP on
both sites. It is authoritative for `lab.internal` and has no upstream (the
lab is offline).

## 1. Narrow it down from the client

```
lon-pc1$ cat /etc/resolv.conf
search lab.internal
nameserver 10.1.20.10
lon-pc1$ cat /run/udhcpc-eth1.lease        # what DHCP actually handed out
lon-pc1$ dig +time=2 +tries=1 @10.1.20.10 www.lab.internal A
```

| Result | Meaning | Next |
|--------|---------|------|
| `nameserver` is not 10.1.20.10 | DHCP option missing or the lease is old | step 2 |
| `connection timed out; no servers could be reached` | packets do not reach the server or the reply does not come back | step 3 |
| `status: REFUSED` / `NXDOMAIN` for a lab name | server answers but has no such record | step 4 |
| `status: NOERROR`, answer present | DNS is fine; the problem is the application or the name used | check the URL |

## 2. DHCP options

```
lon-fw$ grep dns-server /etc/dnsmasq.d/lab.conf
dhcp-option=tag:eth2_10,option:dns-server,10.1.20.10
lon-fw$ cat /var/lib/misc/dnsmasq.leases
```

Renew on the client by restarting its DHCP client (the deploy step starts
`udhcpc`): `kill $(pidof udhcpc)` then `make configure` restarts it.

## 3. Reachability and firewall

```
lon-pc1$ nc -u -z -w 2 10.1.20.10 53; echo $?   # not conclusive for UDP; use dig
lon-fw$ nft list chain inet filter forward | grep -E 'users-dns|man-dns'
    iifname "eth2.10" oifname "eth2.20" udp dport 53 counter packets 12 bytes 840 accept comment "users-dns"
lon-srv1$ tcpdump -ni eth1 port 53
```

Users, servers and Manchester (over the VPN) are allowed udp/53 to the
servers VLAN; the DMZ is not (it must not reach internal systems). If the
query reaches lon-srv1 but no answer comes back, check the server's default
route (`ip route` on lon-srv1 must point at 10.1.20.1).

Large answers fall back to TCP; `users-dns-tcp` allows tcp/53.

## 4. The server

```
lon-srv1$ ps -o pid,args | grep [d]nsmasq
lon-srv1$ netstat -lnu | grep ':53 '
lon-srv1$ grep host-record /etc/dnsmasq.d/lab.conf | grep www
host-record=www.lab.internal,10.1.20.10,2001:db8:10:20::10
lon-srv1$ tail /var/log/netlab/dnsmasq.log         # log-queries is on
```

dnsmasq refuses to start on a config error and logs the line number.
Records are generated from `sot/network.yaml` (every node, every DHCP
reservation, and the `dns.records` list).

## Fix

- Missing or wrong record: add it to `dns.records` in the SoT, `make render configure`.
- Server not running: `make configure` restarts it (the deploy step starts
  any service that is not running) and reports `[service] start dnsmasq`.
- Firewall: change the policy in the SoT, re-run `tests/policy` before
  deploying.
- Prevent recurrence: the blackbox HTTP probe uses an IP address, so DNS
  failure does not trigger it; a DNS probe module in blackbox_exporter would
  be the next addition.
