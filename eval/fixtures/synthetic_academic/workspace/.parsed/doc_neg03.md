# Vortex-Exec: Ephemeral Docker-in-Docker Runner Analysis
Source URL: https://arxiv.example.org/abs/2601.00903
DocID: neg03

Vortex-Exec mounts /var/run/docker.sock to spawn fresh containers per tool call, incurring 1,420ms startup latency and introducing host privilege escalation risks.
