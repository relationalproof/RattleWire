# Dedicated capacity runner

Use a clean Linux x86-64 host under a dedicated unprivileged account.
The [local command](../runner.py) works without Actions. The optional
[workflow template](capacity.yml) belongs in a **private** controller
repository. Keep the public RattleWire repository on GitHub-hosted CI.
See [GitHub's self-hosted runner guidance](https://docs.github.com/en/actions/reference/security/secure-use#hardening-for-self-hosted-runners).

## Inspect a candidate host

This probe reads CPU topology, affinity, isolation and scheduler
counters. It uses Python 3.10+ and leaves no checkout on the target.
Choose CPUs after reading `lscpu -e=CPU,CORE,SOCKET,ONLINE` on that host.
The examples use SSH alias `bench` with an already verified host key.

```sh
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes bench \
  'python3 -B - --worker 1 --clients 2-3 --samples 30' < benchmarks/isolation.py
```

Each sample covers two seconds. Mean and peak activity are fractions.
`above_limit` counts samples over 5%. Exit 2 means missing isolation or
invalid placement, exit 3 means a sibling exceeded the limit, and exit
0 means this idle check passed. Inspect activity on the selected CPUs
as well. Other pinned jobs and interrupts can still affect a trial.

Reserve the selected physical cores, including **every online SMT
sibling**, on the host. For example, with sibling pairs 1/9, 2/10 and
3/11, reserve CPUs `1-3,9-11` and leave 9–11 unused. Keep normal system
work and interrupts on other cores. An administrator can use a Linux
[cgroup v2 isolated partition](https://docs.kernel.org/admin-guide/cgroup-v2.html#cpuset)
and place the runner in it. Verify that the selected CPUs are available
to the runner account and that the union of
`/sys/devices/system/cpu/isolated` and
`/sys/fs/cgroup/cpuset.cpus.isolated` covers the full reservation.
The scripts never modify CPU assignments, cgroups or boot settings.
A guest cannot attest to exclusive access to its underlying host.

## Local run

Install the [build prerequisites](../../README.md#quick-start), Python
3.10+, Git, Go 1.22+ and taskset. Prepare clean checkouts of RattleWire
and [Rattle at the pinned revision](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56).
Build the Rattle compiler in advance. Ensure `go version` works from a
non-interactive shell. Use the full SHA you reviewed for RattleWire.

```sh
export RATTLE_ROOT=/opt/rattle/rattle
revision=REPLACE_WITH_REVIEWED_RATTLEWIRE_SHA
python3 -B -m benchmarks.runner --revision "$revision" --worker 1 --clients 2-3 --check
python3 -B -m benchmarks.runner --revision "$revision" --worker 1 --clients 2-3 \
  --out "build/reserved-$revision-1"
```

The output directory must be new. One account lock prevents overlapping
runs across checkouts. The runner builds the client and native servers,
checks socket boundaries, runs the [four strict stages](../CAPACITY.md#confirm-on-reserved-cpus)
and replays the evidence. It checks the host configuration after building
and compares the toolchain and host again after the trials. A changed
environment or failed stage leaves `runner.json` at the last stage
entered. Require both a successful command and `stage: complete`.
The original [exit codes](../SCHEDULING.md#run-on-reserved-cores) apply
to the timed gate. Preflight and build errors exit 2.

## Optional one-job GitHub runner

1. Create a private controller repository exclusively for trusted benchmark
   operators. Restrict writes and workflow changes, protect `main` and
   limit the `benchmark` environment to that branch. Require a reviewer
   where supported. Copy [capacity.yml](capacity.yml) to
   `.github/workflows/capacity.yml` there. Avoid other workflows and
   untrusted contributors in that repository. A runner label only routes
   jobs. It cannot restrict which workflows can request the runner.
2. Set the controller's Actions variables `WORKER_CPU`, `CLIENT_CPUS` and
   `RATTLE_ROOT` to the values checked above. The workflow checks out
   RattleWire main and compares HEAD to the manually supplied SHA before
   executing project code. A newer main requires a new review and dispatch.
3. Start each job on a clean, disposable machine image with the host
   prerequisites above. Give it no private keys, cloud credentials,
   privileged container sockets or access to sensitive services.
   From a trusted checkout on the administrator's machine, install the
   [pinned runner release](https://github.com/actions/runner/releases/tag/v2.339.1)
   into a new `~/rattlewire-runner` on that image. The installer verifies
   SHA-256 before extraction. It does not register the runner.

   ```sh
   ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes bench \
     'bash -s' < tools/prepare-benchmark-runner
   ```

4. From a Linux administrator workstation with GitHub CLI access to
   [create repository JIT configuration](https://docs.github.com/en/rest/actions/self-hosted-runners#create-configuration-for-a-just-in-time-runner-for-a-repository),
   dispatch the reviewed job, approve it if required, and check the queue
   before starting the runner.

   ```sh
   controller=OWNER/PRIVATE_CONTROLLER
   gh workflow run capacity.yml --repo "$controller" --ref main -f revision="$revision"
   ./tools/start-benchmark-runner "$controller" bench
   ```

   The launcher checks repository visibility and the fresh runner
   directory before requesting a single-job configuration. It streams
   that configuration over SSH. Keep the SSH session open. GitHub CLI
   credentials stay on the administrator workstation. Check the Actions
   job for the benchmark result, since the runner listener's exit status
   describes the listener.
5. Download the `capacity-RUN_ID-ATTEMPT` artifact within 14 days.
   Inspect `runner.json` and replay a complete archive from the same
   RattleWire revision with
   `python3 -B -m benchmarks.confirm_capacity --report DIRECTORY`.
   Preserve diagnostic logs outside the image. Destroy or reimage the
   machine before the next job, including after a failed start. Check the
   private controller for stale offline registrations after interrupted
   setup. [Single-job registration](https://docs.github.com/en/actions/reference/runners/self-hosted-runners#ephemeral-runners-for-autoscaling)
   leaves cleanup of the underlying host to the operator.

To lint the template with its custom runner label, use
`actionlint -config-file benchmarks/deploy/actionlint.yaml benchmarks/deploy/capacity.yml`.
