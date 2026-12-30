"""Offline control-plane tests. No real SSH, scheduler or kernel."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import notebook_host as nh


class HostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        private = patch.object(nh, "PRIVATE", root)
        private.start()
        self.addCleanup(private.stop)
        for f in ("index.md", "sample.md"):
            (root/f).touch()
        (root/"config.tsv").write_text(
            "machine_id\tssh_alias\tlogin_node\tremote_work_root\tscheduler\tforbidden_business_targets\texecution_policy\n"
            f"sample\tentry\tgateway\t{root}\tslurm\tgateway\tscheduler_only\n")
        rule = dict(nodes=["worker"], activation="/example/activate", prefix="/example",
                    limit=300, spec="example", resources=["--time=00:06:00"])
        (root/"sample.jupyter.json").write_text(json.dumps(dict(slurm=rule,direct=rule,sge=rule)))
        self.cfg = dict(project=dict(id="trial"),
                        remote=dict(machine_profile="sample",project_root=str(root/"trial")),
                        jupyter=dict(strategy="slurm",kernel=dict(kernelspec_name="example"),
                                     server=dict(prefix="/example"),seconds=250,cell_timeout=30,
                                     remote_port=8888,span=2))
        self.host = nh.Host(self.cfg)

    def test_scheduler_isolation(self):
        for mode in ["direct","sge"]:
            self.cfg["jupyter"]["strategy"] = mode
            with self.assertRaises(ValueError):
                nh.Host(self.cfg)

    def test_lifetime_increase_keeps_original_identity(self):
        host = self.host
        host.mode = "tmux"
        old = dict(host.settings, seconds=180)
        digest = host.fingerprint(host.rule, old)
        run = "a"*32
        status = "\n".join((run, digest, "-", "busy"))
        with patch.object(host, "shell", side_effect=[status, json.dumps(old)]):
            result = host.status()
            self.assertEqual((result["active_seconds"], result["next_seconds"]), (180,250))
        for settings in [dict(old,wait=90),dict(old,seconds=251),dict(old,port=9911)]:
            with patch.object(host, "shell", return_value=json.dumps(settings)), self.assertRaises(ValueError):
                host.previous_lifetime(run,host.fingerprint(host.rule,settings))
        with patch.object(host, "shell", return_value=json.dumps(old)), self.assertRaises(ValueError):
            host.previous_lifetime(run,"d"*64)
        host.mode="slurm"
        with self.assertRaises(ValueError):
            host.previous_lifetime(run,digest)

    def test_parent_escape(self):
        self.cfg["remote"]["project_root"] += "/../another"
        with self.assertRaises(ValueError):
            nh.Host(self.cfg)

    def test_no_resubmit(self):
        for state in ("busy","uncertain","lost","queued","starting","stopped","unknown","ready"):
            old = dict(state=state, run="a"*32)
            with patch.object(self.host,"status",return_value=old), patch.object(self.host,"shell") as shell:
                self.assertEqual(self.host.start("slurm"),old)
                shell.assert_not_called()

    def test_failed_transport(self):
        with patch.object(self.host,"shell",side_effect=TimeoutError) as shell:
            with self.assertRaises(TimeoutError):
                self.host.start("slurm")
            shell.assert_called_once()

    def test_reused_pid_no_stop(self):
        self.host.run = "b"*32
        with patch.object(self.host,"status",return_value=dict(state="ready",pid=123)), patch.object(self.host,"shell") as shell:
            with self.assertRaises(ValueError):
                self.host.stop("a"*32)
            shell.assert_not_called()

    def test_explicit_mode(self):
        with self.assertRaises(ValueError):
            self.host.start("direct")

    def test_queue_identity(self):
        outputs = ["a"*32+"\n"+self.host.version+"\n123\nqueued-or-starting", "PENDING"]
        with patch.object(self.host,"shell",side_effect=outputs):
            status=self.host.start("slurm")
        self.assertEqual((status["state"],status["job"]),("queued","123"))

    def test_stale_metadata(self):
        with patch.object(self.host,"shell",return_value="a"*32+"\nold\n123\nready\n{}"):
            with self.assertRaises(ValueError):
                self.host.status()

    def test_check_releases_exact_claim(self):
        import threading
        import time
        run = "d"*32
        self.host.run = run
        directory = Path(self.host.base)/run
        directory.mkdir(parents=True)
        directory.parent.chmod(0o700)

        def local(script, data, timeout):
            return subprocess.check_output(["bash","-c",script],input=data,timeout=5).decode()

        def respond():
            for _ in range(100):
                for request in directory.glob("*.request"):
                    key = (directory/"claim/id").read_text()
                    if key != request.stem:
                        return
                    (directory/"claim/id").unlink()
                    (directory/"claim").rmdir()
                    request.with_suffix(".reply").write_text('{"kernel_id":"new"}')
                    return
                time.sleep(0.02)

        with patch.object(self.host,"status",return_value={"state":"ready"}), patch.object(self.host,"shell",side_effect=local):
            worker = threading.Thread(target=respond)
            worker.start()
            self.assertEqual(self.host.request({"action":"check"})["kernel_id"],"new")
            worker.join(4)
        self.assertFalse((directory/"claim").exists())

    def catalog(self):
        file = nh.PRIVATE/"sample.jupyter.json"
        policy = json.loads(file.read_text())
        old = policy["slurm"]
        env = {key:old.pop(key) for key in ("activation","prefix","spec")}
        policy["environments"] = {"first":env, "second":dict(env,prefix="/second",activation="/activate-two")}
        old["allowed_environments"] = ["first","second"]
        file.write_text(json.dumps(policy))
        return policy

    def test_stable_existing_run(self):
        self.catalog()
        self.assertEqual(nh.Host(self.cfg).version,self.host.version)

    def test_named_environment_and_defaults(self):
        self.catalog()
        opts = self.cfg["jupyter"]
        for key in ("server","kernel","remote_port","span"):
            del opts[key]
        opts["environment"]="second"
        host=nh.Host(self.cfg)
        self.assertEqual(host.settings["prefix"],"/second")
        self.assertEqual(host.rule["activation"],"/activate-two")
        self.assertEqual(host.settings["span"],100)

    def test_wrong_mode_or_environment(self):
        self.catalog()
        for name in ("second","unknown"):
            self.cfg["jupyter"]["environment"]=name
            with self.assertRaises(ValueError):
                nh.Host(self.cfg)

    def test_cannot_override_node_or_activation(self):
        policy=self.catalog()
        self.cfg["jupyter"]["server"]["activation_script"]="/untrusted"
        with self.assertRaises(ValueError):
            nh.Host(self.cfg)
        del self.cfg["jupyter"]["server"]["activation_script"]
        policy["environments"]["first"]["nodes"]=["other"]
        (nh.PRIVATE/"sample.jupyter.json").write_text(json.dumps(policy))
        with self.assertRaises(ValueError):
            nh.Host(self.cfg)

    def test_ambiguous_legacy_pair(self):
        policy=self.catalog()
        policy["environments"]["second"]=policy["environments"]["first"]
        (nh.PRIVATE/"sample.jupyter.json").write_text(json.dumps(policy))
        with self.assertRaises(ValueError):
            nh.Host(self.cfg)


class LimitTests(unittest.TestCase):
    def test_policy_precedence(self):
        rule = dict(limit=604800,defaults=dict(cell_timeout=700),
                    ceilings=dict(cell_timeout=900,output_bytes=2048))
        self.assertEqual(nh.resolve_limits("direct",rule,{})["cell_timeout"],700)
        result = nh.resolve_limits("direct",rule,dict(cell_timeout=850))
        self.assertEqual(result["cell_timeout"],850)
        self.assertEqual(result["output_bytes"],2048)
        with self.assertRaises(ValueError):
            nh.resolve_limits("direct",rule,dict(cell_timeout=901))

    def test_persistent_and_scheduler(self):
        for mode,seconds,idle in [("tmux",604800,86400),("direct",604800,86400),
                                  ("sge",14400,3600),("slurm",14400,3600)]:
            policy=nh.resolve_limits(mode,dict(limit=604800),{})
            self.assertEqual((policy["seconds"],policy["idle_timeout"]),(seconds,idle))
            self.assertEqual(policy["output_bytes"],5<<20)
            self.assertEqual(policy["request_bytes"],1<<20)
            self.assertEqual(policy["notebook_bytes"],50<<20)

    def test_legacy(self):
        policy=nh.resolve_limits("direct",dict(limit=1500),dict(seconds=1200,cell_timeout=90))
        self.assertEqual((policy["seconds"],policy["cell_timeout"]),(1200,90))

    def test_no_invalid_limits(self):
        for change in (dict(seconds=1801),dict(cell_timeout=1800),dict(output_bytes=-1),
                       dict(idle_timeout=False),dict(idle_timeout=0),dict(notebook_bytes=1)):
            with self.assertRaises(ValueError):
                nh.resolve_limits("sge",dict(limit=1800),change)

    def test_scheduler_buffer(self):
        self.assertEqual(nh.walltime(["-l","h_rt=00:27:00"],14400),["-l","h_rt=04:02:00"])
        self.assertEqual(nh.walltime(["--time=00:27:00"],1200),["--time=00:22:00"])
        with self.assertRaises(ValueError):
            nh.walltime([],600)


class BudgetTests(unittest.TestCase):
    def test_call_budget(self):
        self.assertEqual(nh.cell_budget(1200), 1200)
        self.assertEqual(nh.cell_budget(1200, 10), 10)
        for value in (False, 0, 9, 1201, 20.0, "20"):
            with self.assertRaises(ValueError):
                nh.cell_budget(1200, value)

    def test_refuse_before_ssh_dispatch(self):
        host = nh.Host.__new__(nh.Host)
        host.run = "a"*32
        host.settings = dict(wait=1200)
        ready = dict(state="ready", evidence=dict(expires=1030, per_call_timeout=True))
        with patch.object(host, "status", return_value=ready), patch.object(host, "shell") as shell, patch.object(nh.time, "time", return_value=1000):
            self.assertEqual(host.request(dict(action="execute", timeout=20))["failure"], "service_budget")
            ready["evidence"].pop("per_call_timeout")
            self.assertEqual(host.request(dict(action="execute", timeout=10))["failure"], "old_service")
            with self.assertRaises(ValueError):
                host.request(dict(action="execute", run="b"*32))
            shell.assert_not_called()

    def test_broker_rechecks_deadline_before_creating_a_kernel(self):
        import ast
        import asyncio
        import hashlib
        from types import SimpleNamespace
        source = Path(nh.__file__).with_name("kernel_service.py")
        tree = ast.parse(source.read_text())
        tree.body = [n for n in tree.body if getattr(n,"name",None) in ("request_timeout","process","require")]
        scope = dict(cfg={"wait":1200}, deadline=100, run="test", hashlib=hashlib, Path=Path,
                     server=SimpleNamespace(poll=lambda:None), time=SimpleNamespace(monotonic=lambda:30))
        exec(compile(tree,str(source),"exec"),scope)
        req = dict(action="execute", notebook="test", kernel_id="new", timeout=60)
        result = asyncio.run(scope["process"](req))
        self.assertFalse(result["dispatched"])
        self.assertEqual(result["failure"], "service_budget")
        for bad in (True, 9, 1201):
            with self.assertRaises(RuntimeError):
                scope["request_timeout"](dict(timeout=bad))
