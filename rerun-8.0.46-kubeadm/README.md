# MySQL 8.0 Under Pressure: rerunnable lab

Two Ubuntu VMs (the k8s-master and k8s-worker nodes), MySQL 8.0.46 installed from Oracle's
generic Linux binary tarball, GTID replication from master to worker, and seven experiments.
Every script prints a header with hostname, user, date and MySQL version, and saves a full copy
of its output to `/root/mysql-lab-evidence/`.

## 0. Prepare (both VMs)
```bash
# copy this folder to both VMs, e.g.
scp -r mysql-lab user@<master-ip>:~ ; scp -r mysql-lab user@<worker-ip>:~
cd ~/mysql-lab
nano config.env          # set SOURCE_IP / REPLICA_IP (and passwords if you want)
```
Make sure port 3306 is free (`sudo ss -ltnp | grep 3306`) and that both VMs have ~2 GB RAM free and ~5 GB of disk.

## 1. Install + replication (~10 min)
| Where | Command |
|---|---|
| master | `sudo ./00-install.sh source` |
| worker | `sudo ./00-install.sh replica` |
| worker | `sudo ./01-setup-replication.sh` (both Running = Yes) |

## 2. Experiments (run in this order)
| # | Where | Command | Runtime | Screenshot the step(s) |
|---|---|---|---|---|
| 0 | master | `sudo ./exp0-baseline.sh` | 5 s | whole output |
| 1 | master | `sudo ./exp1-crash-durability.sh` | ~5 min | **Summary** table + GTID sets + recovery lines |
| 2 | master | `sudo ./exp2-mdl-freeze.sh` | 15 s | Processlist + metadata_locks + blocker |
| 3 | master **then** worker | `sudo ./exp3a-heartbeat-source.sh` then within 20 s on the worker `sudo ./exp3b-replica-lag.sh` | 4 min | worker: the iptables table where Seconds_Behind_Source = 0 while heartbeat age grows |
| 4 | master | `sudo ./exp4-history-list.sh` | ~3 min | INNODB_TRX row + history list climbing + drop after KILL |
| 5 | master | `sudo ./exp5-gap-deadlock.sh` | 15 s | the two data_locks snapshots + deadlock section |
| 6 | master | `sudo ./exp6-redo-capacity.sh` | ~8 min | sysbench lines at 100 MiB and 1 GiB + recovery times |
| 7 | master | `sudo ./exp7-instant-alter.sh` | ~3 min (first run prepares 1M rows) | row-version climb, the INSTANT error, the rebuild timing |

Tunables via env vars, e.g. `sudo DUR=60 ./exp6-redo-capacity.sh`, `sudo COMBOS="1:1 0:0" ./exp1-crash-durability.sh`.

## 3. Screenshots that pass review
- One terminal window, readable font, with the script's `=====` header visible (hostname, user, date, MySQL version) in at least one shot per experiment.
- Show the command you typed at the prompt (`user@k8s-master:~/mysql-lab$ sudo ./exp...`).
- Don't crop away the context. Don't edit the numbers.

## 4. Your numbers will differ from the articles
Different hardware, different run. Report what these runs show. If a result contradicts an article
(e.g. no replica-only rows in exp 1), that's worth noting in the article, not hiding.

## 5. Publish the evidence
```bash
sudo ./collect-evidence.sh      # on each node -> /root/mysql-lab-evidence-<host>-<date>.tar.gz
```
Push this folder + the evidence logs to a public GitHub repo, and link it in the ACE submission.

## 6. Clean up
```bash
sudo systemctl disable --now mysqld
sudo rm -rf /var/lib/mysql /usr/local/mysql* /etc/my.cnf /etc/systemd/system/mysqld.service /root/.my*.cnf
sudo systemctl daemon-reload
```
