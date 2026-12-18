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


class Host:
    def __init__(self, config):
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
        self.rel = str(Path(self.cwd).relative_to(row["remote_work_root"]))
        require(self.rel != "." and re.fullmatch(r"[/a-zA-Z0-9_.-]+", self.cwd) and ".." not in self.cwd, "unsafe root")
        require(self.cwd.startswith("/") and self.cwd == str(Path(self.cwd)), "noncanonical root")
        seconds = int(settings["seconds"])
        wait = int(settings["cell_timeout"])
        port, span = settings.get("remote_port", 18880), settings.get("span", 100)
        require(10 <= wait < seconds-10 and seconds <= rule["limit"], "invalid time")
        require(1024 <= port < port+span <= 65536 and span <= 100, "invalid range")
        self.settings = dict(nodes=rule["nodes"], spec=rule["spec"], prefix=rule["prefix"],
                             seconds=seconds, wait=wait, port=port, span=span, cwd=self.cwd)
        self.base = self.cwd + "/.notebook-" + project
        self.version = hashlib.sha256(json.dumps([mode, rule, self.settings], sort_keys=True).encode()).hexdigest()
        self.guard = f"set -eu; umask 077; cd {self.base}; test \"$(pwd -P)\" = {self.base}; "
        self.guard += 'test "$(stat -c %u .)" = "$(id -u)"; test "$(stat -c %a .)" = 700; '
        self.run = None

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
if test -f exit; then echo stopped; cat exit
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
        require(version == self.version and re.fullmatch("[0-9a-f]{32}", run), "configuration changed")
        self.run = run
        info = dict(state=state, run=run, job=job, path=self.base+"/"+run)
        if more:
            info["evidence"] = json.loads(more[0])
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
                                "--project", self.rel, "--run-id", run, "--script", script.name,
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
        key = uuid.uuid4().hex
        wait = self.settings["wait"] + 60
        request.update(run=self.run)
        payload = json.dumps(request).encode()
        require(len(payload) <= 131072, "request too large")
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
        require("failure" not in data, str(data.get("failure"))+" "+str(data.get("detail")))
        return data
