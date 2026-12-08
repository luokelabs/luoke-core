"""tools/vm_build.py 宿主机这一侧：开关、放进 VM 的东西、起停 VM、收回产物。lume 用假的（一个 shell 脚本，VM 的「运行」就是直接写 out/）。
    python3 -m unittest tests.test_vm_build"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import vm_build as V  # noqa: E402

FAKE_LUME = r"""#!/bin/bash
F=$FAKE; cmd=$1; shift
case $cmd in
  ls) printf '['; sep=""; for s in $F/state.*; do [ -e "$s" ] || continue; n=${s##*/state.}
        printf '%s{"name":"%s","status":"%s"}' "$sep" "$n" "$(cat $s)"; sep=,; done; echo ']';;
  clone) echo stopped > $F/state.$2; echo "clone $1 $2" >> $F/calls;;
  set) echo "set $*" >> $F/calls;;
  run) n=$1
       left=$(cat $F/limit 2>/dev/null || echo 0)
       if [ "$left" -gt 0 ]; then echo $((left - 1)) > $F/limit; echo "run-limit $n" >> $F/calls
         echo "Error: The number of virtual machines exceeds the limit" >&2; exit 1; fi
       echo running > $F/state.$n
       for a in "$@"; do case $a in *:ro) job=${a%:ro};; */out) out=$a;; esac; done
       echo "run $n holds=$(ls $F/work/*.hold 2>/dev/null | wc -l | tr -d ' ')" >> $F/calls
       ls $job/src > $F/srcs
       [ -d $job/src/luoke-search/.git ] && echo "git leaked" >> $F/calls
       mkdir -p $out/stage && echo bin > $out/stage/luoke-search
       echo ${FAKE_RC:-0} > $out/rc; echo "guest log" > $out/run.log; echo stopped > $F/state.$n;;
  stop) echo "stop $1" >> $F/calls;;
  delete) rm -f $F/state.$1; echo "delete $1" >> $F/calls;;
esac
"""


class VMBuildTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        t = self.t
        os.makedirs(f"{t}/home/.lume/rel-image")
        open(f"{t}/home/.lume/rel-image/disk.img", "w").close()
        os.makedirs(f"{t}/work")
        os.makedirs(f"{t}/db")
        for n in ("daily-28170.cvd.sign", "daily.cvd", "main.cvd"):
            open(f"{t}/db/{n}", "w").close()
        with open(f"{t}/versions.json", "w") as f:       # 更新脚本用 sigtool 核过写的，和文件名里的可以不一样
            json.dump({"main": "63", "bytecode": "339", "daily": "28178"}, f)
        os.makedirs(f"{t}/acc/.git")
        os.makedirs(f"{t}/acc/scripts")
        with open(f"{t}/acc/.luoke-commit", "w") as f:
            f.write("a" * 40 + "\n")
        with open(f"{t}/lume", "w") as f:
            f.write(FAKE_LUME)
        os.chmod(f"{t}/lume", 0o755)
        with open(f"{t}/ps", "w") as f:            # 假的 ps：整机的进程表在 ps.out 里，默认没有 VM 进程
            f.write(f"#!/bin/sh\ncat {t}/ps.out 2>/dev/null\n")
        os.chmod(f"{t}/ps", 0o755)
        self.lab = f"{t}/lab.json"
        self.write_lab({"enabled": True, "work_dir": f"{t}/work", "clamav_db": f"{t}/db"})
        self.saved = (V.LUME, dict(V.ENV), V.lab_config.PATH, os.environ.get("HOME"), V.time.sleep, V.PS)
        V.LUME, V.PS = f"{t}/lume", f"{t}/ps"
        V.lab_config.PATH = self.lab          # lab_config 在导入时就定了路径
        V.ENV.update(FAKE=t, FAKE_RC="0")
        os.environ["HOME"] = f"{t}/home"
        V.time.sleep = lambda s: None

    def tearDown(self):
        V.LUME, env, V.lab_config.PATH, home, V.time.sleep, V.PS = self.saved
        V.ENV.clear()
        V.ENV.update(env)
        if home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = home
        shutil.rmtree(self.t, ignore_errors=True)

    def write_lab(self, vm: dict):
        with open(self.lab, "w") as f:
            json.dump({"vm_build": vm}, f)

    def calls(self) -> str:
        with open(f"{self.t}/calls") as f:
            return f.read()

    def test_switch_defaults_off_and_internal_only(self):
        self.assertTrue(V.enabled("internal-1109-4"))
        self.assertTrue(V.enabled("local-1109-1200"))
        self.assertFalse(V.enabled("beta2"))
        self.assertFalse(V.enabled("beta2-rc1"))
        self.write_lab({"enabled": True, "for": ["internal-", "beta"]})
        self.assertTrue(V.enabled("beta2"))
        self.write_lab({})
        self.assertFalse(V.enabled("internal-1109"))
        os.remove(self.lab)
        self.assertFalse(V.enabled("internal-1109"))

    def test_clamav_version_from_versions_file(self):
        self.assertEqual(V.clamav_version(f"{self.t}/db"), "28178")
        self.assertEqual(V.clamav_version(f"{self.t}/db/"), "28178")
        os.remove(f"{self.t}/versions.json")
        self.assertEqual(V.clamav_version(f"{self.t}/db"), "")

    def test_image_version_changes_with_disk(self):
        v = V.image_version()
        self.assertTrue(v.startswith("rel-image@"))
        os.utime(f"{self.t}/home/.lume/rel-image/disk.img", (1, 1))
        self.assertEqual(V.image_version(), "rel-image@1")
        self.assertEqual(V.image_version("missing"), "")

    def test_build_copies_back_and_cleans_up(self):
        stage = f"{self.t}/stage"
        V.build_search(f"{self.t}/acc", stage)
        with open(f"{stage}/luoke-search") as f:
            self.assertEqual(f.read().strip(), "bin")
        c = self.calls()
        self.assertIn("holds=1", c)               # 编的时候挂着 hold，管家不起新的 CI VM
        self.assertNotIn("git leaked", c)          # 源码快照不带 .git
        self.assertIn("delete reljob-", c)
        self.assertEqual([f for f in os.listdir(f"{self.t}/work") if f.endswith(".hold")], [])
        self.assertEqual(V.vms(), [])

    def test_only_logs_kept_after_copy_back(self):
        V.build_search(f"{self.t}/acc", f"{self.t}/stage")
        (run,) = os.listdir(f"{self.t}/work/rel")
        self.assertEqual(sorted(os.listdir(f"{self.t}/work/rel/{run}/out")), ["job.json", "rc", "run.log"])
        self.assertFalse(os.path.exists(f"{self.t}/work/rel/{run}/job"))
        self.assertIn(f"-{os.getpid()}-", run)

    def test_leftovers_from_a_killed_run_are_cleaned(self):
        dead = 999999
        while V.alive(dead):
            dead += 1
        open(f"{self.t}/work/release-{dead}.hold", "w").close()
        open(f"{self.t}/work/release-{os.getpid()}.hold.keep", "w").close()
        with open(f"{self.t}/state.reljob-core-{dead}-120000", "w") as f:
            f.write("running")
        with open(f"{self.t}/state.cijob-1109-120000-0", "w") as f:
            f.write("running")
        os.makedirs(f"{self.t}/work/rel")
        for i in range(V.KEEP_RUNS + 3):
            os.makedirs(f"{self.t}/work/rel/old{i:02d}")
            os.utime(f"{self.t}/work/rel/old{i:02d}", (i, i))
        V.build_search(f"{self.t}/acc", f"{self.t}/stage")
        self.assertFalse(os.path.exists(f"{self.t}/work/release-{dead}.hold"))
        self.assertIn(f"delete reljob-core-{dead}-120000", self.calls())
        self.assertNotIn("delete cijob", self.calls())           # CI 的 VM 不碰
        runs = os.listdir(f"{self.t}/work/rel")
        self.assertLessEqual(len(runs), V.KEEP_RUNS + 1)
        self.assertNotIn("old00", runs)

    def test_tool_failures_are_in_errors(self):
        for e in (subprocess.CalledProcessError(1, "rsync"), subprocess.TimeoutExpired("lume", 600), FileNotFoundError("x")):
            self.assertIsInstance(e, V.ERRORS)

    def test_failure_raises_and_still_cleans_up(self):
        V.ENV["FAKE_RC"] = "3"
        with self.assertRaises(V.Stop) as e:
            V.build_search(f"{self.t}/acc", f"{self.t}/stage")
        self.assertIn("退出码 3", str(e.exception))
        self.assertIn("delete reljob-", self.calls())
        self.assertEqual([f for f in os.listdir(f"{self.t}/work") if f.endswith(".hold")], [])

    def test_no_image_stops_before_cloning(self):
        shutil.rmtree(f"{self.t}/home/.lume/rel-image")
        with self.assertRaises(V.Stop):
            V.build_search(f"{self.t}/acc", f"{self.t}/stage")
        self.assertFalse(os.path.exists(f"{self.t}/calls"))

    def test_scan_needs_virus_db(self):
        os.remove(f"{self.t}/versions.json")
        with self.assertRaises(V.Stop) as e:
            V.build_scan(f"{self.t}/acc", f"{self.t}/stage")
        self.assertIn("病毒库", str(e.exception))

    def holds(self) -> list:
        return sorted(f for f in os.listdir(f"{self.t}/work") if f.endswith(".hold"))

    def test_session_hold_spans_several_builds(self):
        h = V.SessionHold()
        h.take()
        h.take()                                               # 重复占没关系
        self.assertEqual(self.holds(), [f"release-session-{os.getpid()}.hold"])
        V.build_search(f"{self.t}/acc", f"{self.t}/stage")
        V.build_search(f"{self.t}/acc", f"{self.t}/stage2")
        self.assertEqual(self.calls().count("holds=2"), 2)     # 每台自己的 hold 加整段的
        self.assertEqual(self.holds(), [f"release-session-{os.getpid()}.hold"])   # 一台编完不收整段的
        h.drop()
        h.drop()
        self.assertEqual(self.holds(), [])
        h.take()                                               # 放开以后还能再占
        self.assertEqual(len(self.holds()), 1)
        h.drop()

    def test_dead_session_hold_is_cleaned_live_one_kept(self):
        dead = 999999
        while V.alive(dead):
            dead += 1
        open(f"{self.t}/work/release-session-{dead}.hold", "w").close()
        h = V.SessionHold()
        h.take()
        V.clean_stale()
        self.assertEqual(self.holds(), [f"release-session-{os.getpid()}.hold"])
        h.drop()

    def test_session_hold_dropped_at_exit(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import vm_build as V; V.lab_config.PATH = sys.argv[2]; "
                "V.SessionHold().take(); sys.exit(3)")
        r = subprocess.run([sys.executable, "-c", code, os.path.join(ROOT, "tools"), self.lab])
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.holds(), [])

    def test_waits_when_two_vms_running(self):
        for n in ("cijob-a", "cijob-b"):
            with open(f"{self.t}/state.{n}", "w") as f:
                f.write("running")
        with self.assertRaises(V.Stop) as e:
            V.wait_for_slot(max_wait=0)
        self.assertIn("2 台", str(e.exception))
        os.remove(f"{self.t}/state.cijob-b")
        V.wait_for_slot(max_wait=0)

    VZ = "/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine"

    def host_procs(self, *owners):
        with open(f"{self.t}/ps.out", "w") as f:
            f.write("root /sbin/launchd\nqa /usr/libexec/com.apple.Virtualization.VirtualMachineHelper\n")    # 不算
            for u in owners:
                f.write(f"{u} {self.VZ}\n")

    def test_counts_vms_of_other_accounts(self):
        """lume ls 只看得见本账户的：整机的 VM 进程更多时按进程数算（internal-1204：别的账户的 VM 看不见，撞上上限）"""
        with open(f"{self.t}/state.cijob-a", "w") as f:
            f.write("running")
        self.host_procs("luoke-release", "qa")
        self.assertEqual(V.running_vms()[0], 2)
        with self.assertRaises(V.Stop) as e:
            V.wait_for_slot(max_wait=0)
        self.assertIn("2 台", str(e.exception))
        self.assertIn("qa 1", str(e.exception))
        self.host_procs("luoke-release")
        V.wait_for_slot(max_wait=0)
        self.host_procs()                       # 进程表里看不到、lume 说在跑：照 lume 的算
        os.remove(f"{self.t}/state.cijob-a")
        for n in ("cijob-a", "cijob-b"):
            with open(f"{self.t}/state.{n}", "w") as f:
                f.write("running")
        self.assertEqual(V.running_vms()[0], 2)

    def test_ps_failure_falls_back_to_lume(self):
        V.PS = f"{self.t}/no-ps"
        self.assertEqual(V.host_vm_owners(), [])
        V.wait_for_slot(max_wait=0)

    def test_vm_limit_at_start_waits_and_retries(self):
        """lume run 撞上台数上限：不是编失败，回去等空位再起同一台（不重新克隆），直到起来"""
        with open(f"{self.t}/limit", "w") as f:
            f.write("2")
        waits = []
        real = V.wait_for_slot
        with unittest.mock.patch.object(V, "wait_for_slot", lambda max_wait=V.MAX_WAIT, poll=15: (waits.append(max_wait), real(max_wait, poll))):
            V.build_search(f"{self.t}/acc", f"{self.t}/stage")
        c = self.calls()
        self.assertEqual(c.count("run-limit "), 2)
        self.assertEqual(c.count("clone "), 1)
        self.assertIn("holds=1", c)                 # 第三次起来了
        self.assertEqual(len(waits), 3)              # 开始一次，撞上两次各回去等一次
        self.assertTrue(all(w <= V.MAX_WAIT for w in waits[1:]))
        self.assertIn("delete reljob-", c)

    def test_vm_limit_retries_are_bounded(self):
        with open(f"{self.t}/limit", "w") as f:
            f.write("99")
        with unittest.mock.patch.object(V, "MAX_WAIT", 0):
            with self.assertRaises(V.Stop) as e:
                V.build_search(f"{self.t}/acc", f"{self.t}/stage")
        self.assertIn("上限", str(e.exception))
        self.assertEqual(self.calls().count("run-limit "), 1)
        self.assertIn("delete reljob-", self.calls())
        self.assertEqual([f for f in os.listdir(f"{self.t}/work") if f.endswith(".hold")], [])

    def test_core_is_git_archive_of_head(self):
        repo = f"{self.t}/core"
        os.makedirs(repo)
        run = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True)  # noqa: E731
        run("init", "-q")
        with open(f"{repo}/tracked", "w") as f:
            f.write("x")
        run("add", "tracked")
        run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
        open(f"{repo}/untracked", "w").close()
        job = V.Job("t")
        job.core(repo)
        self.assertEqual(sorted(os.listdir(f"{job.job}/src/luoke-core")), ["tracked"])
        self.assertEqual(len(job.record["sources"]["luoke-core"]), 40)

    def test_the_built_engine_goes_in_as_a_directory(self):
        built = f"{self.t}/engine.noindex/luoke-engine-0.1.0-macos-arm64"
        os.makedirs(built)
        for n in ("luoke-engine", "LICENSE"):
            with open(f"{built}/{n}", "w") as f:
                f.write(n)
        os.symlink("/etc/hosts", f"{built}/link")
        job = V.Job("t")
        self.assertEqual(V.engine_inputs(job, {}), {})
        g = V.engine_inputs(job, {"LUOKE_ENGINE_PKG": built, "LUOKE_ENGINE_VERSION": "0.1.0"})
        self.assertEqual(g, {"LUOKE_ENGINE_PKG": f"{V.GJOB}/files/luoke-engine-0.1.0-macos-arm64", "LUOKE_ENGINE_VERSION": "0.1.0"})
        inside = f"{job.job}/files/luoke-engine-0.1.0-macos-arm64"
        self.assertEqual(sorted(os.listdir(inside)), ["LICENSE", "link", "luoke-engine"])
        self.assertTrue(os.path.islink(f"{inside}/link"))          # 链接照拷成链接，不把外面的文件拷进去
        with self.assertRaises(V.Stop):           # 只收编好的目录
            V.engine_inputs(V.Job("u"), {"LUOKE_ENGINE_PKG": f"{built}/LICENSE", "LUOKE_ENGINE_VERSION": "0.1.0"})

if __name__ == "__main__":
    unittest.main()
