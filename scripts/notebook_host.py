"""Profile-gated SSH transport for private shared POSIX filesystems."""
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
PRIVATE = Path(os.getenv("REMOTE_HPC_OPERATOR_CONFIG_DIR", HERE.parent / "references/machines/local"))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def label(value):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", value), "invalid label")
    return value


def resolve_rule(policy, mode, settings):
    """Resolve only approved triples. Hash the selected rule, never the whole catalog."""
    require(mode in ("direct", "slurm", "tmux", "sge") and mode in policy, "mode unavailable")
    rule = dict(policy[mode])
    fields = {"activation", "prefix", "spec"}
    name = settings.get("environment")
    kernel = settings.get("kernel", {})
    server = settings.get("server", {})
    spec = kernel.get("kernelspec_name")
    prefix = server.get("prefix")
    allowed = rule.pop("allowed_environments", None)
    if allowed is None:
        require(fields <= rule.keys(), "incomplete legacy rule")
        require(name is None or name == Path(rule["prefix"]).name, "unknown environment")
    else:
        require(not fields.intersection(rule), "mixed environment formats")
        require(isinstance(allowed, list) and allowed and len(set(allowed)) == len(allowed),
                "invalid environment list")
        catalog = policy["environments"]
        choices = {}
        for key in allowed:
            entry = catalog.get(label(key))
            require(isinstance(entry, dict) and set(entry) == fields, "invalid environment entry")
            choices[key] = entry
        if name is not None:
            require(label(name) in choices, "environment not approved for mode")
            entry = choices[name]
        else:
            matches = [e for e in choices.values() if (e["prefix"], e["spec"]) == (prefix, spec)]
            require(len(matches) == 1, "need a unique approved prefix and kernelspec")
            entry = matches[0]
        rule.update(entry)
    require(name is not None or (prefix and spec), "missing environment selection")
    require(prefix is None or prefix == rule["prefix"], "wrong server")
    require(spec is None or spec == rule["spec"], "wrong spec")
    require(settings.get("same_environment", True) is True, "split environments unsupported")
    for section in (server, kernel):
        nested = section.get("environment", {})
        for source in (section, nested):
            require(source.get("activation_script", rule["activation"]) == rule["activation"],
                    "wrong activation")
            require(source.get("prefix", rule["prefix"]) == rule["prefix"], "wrong prefix")
        require(nested.get("name", name) == name, "environment conflict")
    return rule


MIB = 1024 * 1024


def resolve_limits(mode, rule, settings):
    """Skill defaults < machine defaults < project. Always apply machine caps."""
    persistent = mode in ("direct", "tmux")
    base = dict(seconds=604800 if persistent else 14400,
                idle_timeout=86400 if persistent else 3600, cell_timeout=1800,
                output_bytes=5*MIB, notebook_bytes=50*MIB, request_bytes=MIB,
                archive_bytes=128*MIB)
    caps = dict(seconds=rule["limit"], idle_timeout=rule["limit"], cell_timeout=3300,
                output_bytes=16*MIB, notebook_bytes=128*MIB, request_bytes=4*MIB,
                archive_bytes=512*MIB)
    defaults = rule.get("defaults", {})
    maxima = rule.get("ceilings", {})
    require(set(defaults) <= base.keys() and set(maxima) <= base.keys()-{"seconds"},
            "unknown machine limit")
    require(all(type(v) is int and v>0 for v in defaults.values()), "invalid defaults")
    caps.update(maxima)
    require(all(type(v) is int and v > 0 for v in caps.values()), "invalid ceiling")
    result = {}
    for key, value in base.items():
        cap = caps[key]
        if key == "cell_timeout":
            cap = min(cap, 3300, result["seconds"]-11)
        value = settings.get(key, min(defaults.get(key, value), cap))
        require(type(value) is int and 0 < value <= cap, "invalid or excessive "+key)
        result[key] = value
    require(result["cell_timeout"] >= 10 and result["output_bytes"] >= 1024
            and result["request_bytes"] >= 1024 and result["notebook_bytes"] >= 1024
            and result["archive_bytes"] >= result["output_bytes"], "invalid limit combination")
    return result


def walltime(resources, seconds):
    """Preserve the scheduler argument style and reserve two minutes for shutdown."""
    total = seconds + 120
    stamp = f"{total//3600:02d}:{total//60%60:02d}:{total%60:02d}"
    matches = [i for i, arg in enumerate(resources) if arg.startswith(("--time=", "h_rt="))]
    require(len(matches)==1, "need one walltime argument")
    args = list(resources)
    i = matches[0]
    args[i] = args[i].split("=")[0]+"="+stamp
    return args


def cell_budget(limit, timeout=None):
    value = limit if timeout is None else timeout
    require(type(value) is int and 10 <= value <= limit, "invalid cell timeout")
    return value


class Host:
    def __init__(self, config, checkout=None):
        remote, settings = config["remote"], config["jupyter"]
        machine = self.machine = label(remote["machine_profile"])
        project = label(config["project"]["id"])
        with (PRIVATE / "config.tsv").open() as index:
            row, = [r for r in csv.DictReader(index, delimiter="\t") if r["machine_id"] == machine]
        for required in ("index.md", machine+".md"):
            require((PRIVATE/required).is_file(), "missing private profile")
        policy = json.loads((PRIVATE / (machine + ".jupyter.json")).read_text())
        mode = self.mode = settings["strategy"]
        self.rule = rule = resolve_rule(policy, mode, settings)
        if mode in ("slurm", "sge"):
            require(row["scheduler"] == mode, "scheduler mismatch")
        elif mode == "direct":
            require(row["execution_policy"] == "profile_controlled" and len(rule["nodes"]) == 1
                    and rule["nodes"][0] not in row["forbidden_business_targets"].split(","), "direct forbidden")
        else:
            require(mode == "tmux" and row["scheduler"] == "slurm", "unsupported")
        require(rule["nodes"] and all(label(n).split(".")[0]!=row["login_node"].split(".")[0] for n in rule["nodes"]), "login node forbidden")
        require(Path(rule["activation"]).is_absolute() and Path(rule["prefix"]).is_absolute(), "absolute software paths required")
        self.alias = label(row["ssh_alias"])
        self.cwd = remote["project_root"]
        # Keep the original route for every project under the machine default.
        root = Path(row["remote_work_root"])
        self.registered = not Path(self.cwd).is_relative_to(root)
        if self.registered:
            entry = PRIVATE / (machine + ".projects") / project
            require(checkout is not None and entry.is_file() and not entry.is_symlink(),
                    "project root outside default needs private registration")
            st = entry.stat()
            require(st.st_uid == os.getuid() and st.st_mode & 0o777 == 0o600,
                    "insecure project registration")
            require(entry.read_text().splitlines() == [str(checkout), self.cwd],
                    "project checkout or remote root differs from registration")
            self.rel = project
        else:
            self.rel = str(Path(self.cwd).relative_to(root))
        require(self.rel != "." and self.cwd != "/" and re.fullmatch(r"[/a-zA-Z0-9_.-]+", self.cwd) and ".." not in self.cwd, "unsafe root")
        require(self.cwd.startswith("/") and self.cwd == str(Path(self.cwd)), "noncanonical root")
        limits = resolve_limits(mode, rule, settings)
        seconds = limits.pop("seconds")
        wait = limits.pop("cell_timeout")
        port, span = settings.get("remote_port", 18880), settings.get("span", 100)
        require(10 <= wait < seconds-10 and seconds <= rule["limit"], "invalid time")
        require(1024 <= port < port+span <= 65536 and span <= 100, "invalid range")
        self.settings = dict(nodes=rule["nodes"], spec=rule["spec"], prefix=rule["prefix"],
                             seconds=seconds, wait=wait, port=port, span=span, cwd=self.cwd)
        self.base = self.cwd + "/.notebook-" + project
        old_rule = {k:v for k,v in rule.items() if k not in
                    ("previous_limit","defaults","ceilings","scale_walltime")}
        old_rule["limit"] = rule.get("previous_limit", rule["limit"])
        old_settings = dict(self.settings, seconds=settings.get("seconds",1200),
                            wait=settings.get("cell_timeout",90))
        self.legacy_version = self.fingerprint(old_rule, old_settings)
        self.settings.update(limits)
        if mode in ("sge","slurm") and rule.get("scale_walltime"):
            rule["resources"] = walltime(rule["resources"],seconds)
        self.version = self.fingerprint(rule, self.settings)
        self.guard = f"set -eu; umask 077; cd {self.base}; test \"$(pwd -P)\" = {self.base}; "
        self.guard += 'test "$(stat -c %u .)" = "$(id -u)"; test "$(stat -c %a .)" = 700; '
        self.run = None

    def fingerprint(self, policy, options):
        payload = json.dumps([self.mode, policy, options], sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def previous_lifetime(self, run, version):
        # A longer future lifetime must not detach a live direct/tmux run.
        # Keep the original deadline. No scheduler, resource or identity drift.
        require(self.mode in ("direct", "tmux") and re.fullmatch("[0-9a-f]{64}", version),
                "configuration changed")
        saved = json.loads(self.shell(self.guard + f"cd {run}; test ! -L settings; cat settings"))
        previous = saved["seconds"]
        require(type(previous) is int and self.settings["wait"] + 10 < previous < self.settings["seconds"]
                and saved == dict(self.settings, seconds=previous)
                and self.fingerprint(self.rule, saved) == version, "configuration changed")
        return previous

    def shell(self, script, data=None, timeout=45):
        result = subprocess.run(["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                                 "-oConnectTimeout=12", self.alias, script],
                                input=data or b"", stdout=subprocess.PIPE, timeout=timeout)
        if result.returncode:
            raise RuntimeError("SSH or remote operation failed; inspect before retry")
        return result.stdout.decode().strip()

    def status(self):
        result = self.shell(f"if ! test -d {self.base}; then echo absent; exit; fi; " + self.guard + '''
if ! test -f current; then echo unknown; exit; fi
read id < current
case "$id" in *[!0-9a-f]*|"") exit 2;; esac
test ! -L "$id"
cd "$id"
echo "$id"
cat version
cat job 2>/dev/null || echo -
if test -f exit; then echo stopped; cat exit; if test -f shutdown; then cat shutdown; fi
elif test -f uncertain; then echo uncertain
elif test -d claim; then echo busy
elif test -f ready; then
  if test $(($(date +%s)-$(cat heartbeat))) -gt 20; then echo lost; else echo ready; fi
  cat ready
elif test -f job; then echo queued-or-starting
else echo pending
fi''').splitlines()
        if len(result) == 1:
            return {"state": result[0]}
        run, version, job, state, *more = result
        require(re.fullmatch("[0-9a-f]{32}", run), "invalid run")
        self.run = run
        info = dict(state=state, run=run, job=job, path=self.base+"/"+run)
        if state != "stopped" and version not in (self.version, self.legacy_version):
            info["active_seconds"] = self.previous_lifetime(run, version)
            info["next_seconds"] = self.settings["seconds"]
        if version == self.legacy_version:
            info["legacy_service"] = True
        if more:
            info["evidence"] = json.loads(more[0])
        if state == "stopped" and len(more)>1:
            info["shutdown"] = json.loads(more[1])
        if state == "ready":
            evidence = info["evidence"]
            require(evidence["run"]==run and evidence["host"] in self.rule["nodes"]
                    and evidence["cwd"]==self.cwd and evidence["spec"]==self.settings["spec"]
                    and (self.mode not in ("slurm","sge") or job==evidence["job"]), "remote identity changed")
        if state == "queued-or-starting" and job.isdigit():
            if self.mode == "slurm":
                phase = self.shell(f"squeue -h -j {job} -o %T")
            else:
                phase = self.shell("qstat -u \"$USER\" | awk '$1=="+job+"{print $5}'")
            info["state"] = {"qw":"queued", "PENDING":"queued", "r":"starting", "RUNNING":"starting"}.get(phase, "unknown")
        return info

    def start(self, consent, previous=None):
        require(consent == self.mode, "explicit mode required")
        old = self.status()
        if old["state"] != "absent":
            if old["state"] != "stopped" or previous != old["run"]:
                return old
        run = uuid.uuid4().hex
        directory = self.base + "/" + run
        pre = f'''set -eu
umask 077
cd {self.cwd}
test "$(pwd -P)" = {self.cwd}
'''
        if old["state"] == "absent":
            pre += f"mkdir {self.base}\n"
        else:
            pre += f'test "$(cat {self.base}/current)" = {old["run"]}\nmkdir {self.base}/{old["run"]}/replaced\n'
        self.shell(pre + f'''cd {self.base}
mkdir {run}
echo {self.version} > {run}/version
echo {run} > next
mv next current
cd {run}
cat > kernel_service.py
''', (HERE/"kernel_service.py").read_bytes())
        rule = self.rule
        launch = f'''#!/bin/bash
set -e
umask 077
cd {directory}
trap 'echo $? > exit.tmp; mv exit.tmp exit' EXIT
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
source {shlex.quote(rule["activation"])}
cd {directory}
python -u kernel_service.py
'''
        command = self.guard + f"cd {run}; "
        self.shell(command+"cat > settings", json.dumps(self.settings).encode())
        self.shell(command+"cat > launch", launch.encode())
        if self.mode == "tmux":
            with tempfile.NamedTemporaryFile("w") as script:
                script.write(f"#!/bin/bash\nexec bash {directory}/launch >{directory}/log 2>&1\n")
                script.flush()
                subprocess.run([str(HERE/"submit_existing_tmux_task.sh"), "--machine", self.machine,
                                "--project", self.rel,
                                *(["--registered-cwd", self.cwd] if self.registered else []),
                                "--run-id", run, "--script", script.name,
                                "--non-blocking"], check=True, stdout=subprocess.PIPE,
                               env=dict(os.environ, REMOTE_HPC_OPERATOR_CONFIG_DIR=str(PRIVATE)))
        elif self.mode == "direct":
            node = label(rule["nodes"][0])
            inner = f"cd {directory} || exit 1; umask 077; nohup bash launch </dev/null >log 2>&1 &"
            self.shell("ssh -oBatchMode=yes -oStrictHostKeyChecking=yes "+node+" "+shlex.quote(inner))
        else:
            args = (["sbatch","--parsable","--output=log","--error=log"] if self.mode == "slurm"
                    else ["qsub","-terse","-S","/bin/bash","-cwd","-j","y","-o",directory+"/log"])
            submit = shlex.join(args + rule["resources"] + ["launch"])
            self.shell(command + f"job=$({submit}); " + 'echo "${job%%;*}" > job')
        return self.status()

    def stop(self, run):
        state = self.status()
        require(self.run == run and state["state"] == "ready", "wrong or inactive run")
        self.shell(self.guard + f"cd {run}; mkdir claim; touch stop")

    def request(self, request):
        state = self.status()
        require(state["state"] == "ready", "not ready: "+state["state"])
        require(not state.get("legacy_service") or request["action"]=="check",
                "legacy service: inspect and finish with its original client")
        key = uuid.uuid4().hex
        timeout = cell_budget(self.settings["wait"], request.get("timeout"))
        if request["action"] == "execute":
            require(request.get("run", self.run) == self.run, "run changed")
            evidence = state["evidence"]
            if timeout != self.settings["wait"] and not evidence.get("per_call_timeout"):
                return dict(failure="old_service", dispatched=False, run=self.run)
            remaining = int(evidence["expires"] - time.time())
            if remaining <= timeout + 10:
                return dict(failure="service_budget", dispatched=False, run=self.run,
                            timeout=timeout, remaining=remaining)
        wait = timeout + 60
        request.update(run=self.run)
        payload = json.dumps(request, ensure_ascii=False).encode()
        require(len(payload) <= self.settings["request_bytes"], "request too large")
        result = self.shell(self.guard + f'''cd {self.run}
mkdir claim || exit 12
test ! -e uncertain
test ! -e exit
test ! -e stop
printf %s {key} > claim/id
sed "1s/^{{/{{\\\"created\\\":$(date +%s),/" > {key}.tmp
mv {key}.tmp {key}.request
for i in $(seq 1 {wait}); do
  if test -f {key}.reply; then
    cat {key}.reply
    exit 0
  fi
  sleep 1
done
exit 13''', payload, timeout=wait+20)
        data = json.loads(result)
        if data.get("failure") == "service_budget" and data.get("dispatched") is False:
            return data
        require("failure" not in data, str(data.get("failure"))+" "+str(data.get("detail")))
        return data
