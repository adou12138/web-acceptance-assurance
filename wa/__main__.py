"""wa 唯一入口。

用法：
    wa install [--host H]
    wa activate [--host H]                 # hook JSON 从 stdin 读取
    wa guide [--list|--section=X|--all --out F] [--json]
    wa doctor [--context] [--all-hosts] [--no-global-leak] [--check-registry]
    wa verdict ...                         # 唯一签发出口，不经 MCP 暴露
    wa <A-layer-command> [argv...]         # 原样 subprocess 透传
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from . import capabilities, doctor, guide, locks, verdict as verdict_mod
from .hosts import get_host
from .paths import repo_root, state_file
from .registry import command_map
from .tools.gen_registry import A_LAYER_COUNT
from .workspace import current_workspace


def _emit_json(value) -> None:
    sys.stdout.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def _install(root: Path, host: str | None) -> int:
    canonical, host_cfg = get_host(host, root)
    from .tools.gen_registry import scan, volatile_from_ast
    entries = scan(root)  # 黄金样本断言；生成结果必须与已提交 registry 一致。
    from .registry import load_registry
    committed = load_registry(root)["a_commands"]
    by_name = {entry["cmd"]: entry for entry in committed}
    generated_by_name = {entry["cmd"]: entry for entry in entries}
    drift: list[str] = []
    if set(by_name) != set(generated_by_name):
        drift.append("command_set")
    for name in sorted(set(by_name) & set(generated_by_name)):
        old, new = by_name[name], generated_by_name[name]
        if old.get("script") != new.get("script"):
            drift.append(f"{name}:script")
        if sorted(old.get("subcommands") or []) != new["subcommands"]:
            drift.append(f"{name}:subcommands")
        if sorted(old.get("argv_contract") or []) != sorted(new["argv_contract"]):
            drift.append(f"{name}:argv_contract")
        if sorted(old.get("volatile_fields") or []) != new["volatile_fields"]:
            drift.append(f"{name}:volatile_fields")
        for field in ("cwd_base", "output_target", "exit_codes",
                      "cli_confirm_flags", "state_confirm_fields",
                      "effect_class", "wa_forwarding"):
            if old.get(field) != new.get(field):
                drift.append(f"{name}:{field}")
    if drift:
        sys.stderr.write(
            "registry_drift: " + ", ".join(drift[:30]) +
            "\n先运行 python -m wa.tools.gen_registry --write，审查差异后重新 install；"
            "install 不会静默改写 registry。\n")
        return 2
    actual_volatile = volatile_from_ast(root)
    registry_volatile = {x["cmd"]: x["volatile_fields"] for x in entries}
    core_sha, _ = locks.content_tree_hash(root, "core")
    wa_sha, _ = locks.content_tree_hash(root, "wa")
    path = state_file()
    with locks.state_lock(path):
        previous, read_error = locks.read_state(path)
        if read_error and read_error not in {"install_missing"}:
            # 旧文件损坏不静默覆盖：保留现场，要求人工移走后重跑。
            sys.stderr.write(f"FATAL {read_error}: {path}\n")
            return 2
        payload = locks.new_state(core_sha, wa_sha, registry_volatile, previous)
        payload["host"] = canonical
        payload["expected_anchor"] = {
            "source": host_cfg.get("expected_anchor", "hook_env"),
            "trust_level": host_cfg.get("trust_level", "L1"),
            "verified": False,
        }
        payload["registry_volatile_ast"] = actual_volatile
        # §7 要求安装期登记全部锚点路径与哈希；§5 原子写清单需含此载体。
        # 三态登记：{"hash": hex}（正常）/ {"missing": true}（安装时缺失）。
        payload["plan_anchors"] = {
            rel: ({"hash": locks.hashlib.sha256(locks.file_bytes(root / rel)
                                                ).hexdigest()}
                  if (root / rel).is_file() else {"missing": True})
            for rel in doctor.ANCHOR_FILES
        }
        locks.atomic_write_state(path, payload)
    _emit_json({"ok": True, "epoch": payload["epoch"], "host": canonical,
                "expected_core_sha": core_sha, "expected_wa_self_sha": wa_sha,
                "state_file": str(path), "expected_anchor": payload["expected_anchor"]})
    return 0


def main(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    root = repo_root()

    # 全局 --host 只允许出现在 wa 自有命令前；A 层脚本若自己也有 --host，
    # 必须原样透传，不能被 wa 截获。
    host_name = None
    if raw and raw[0] == "--host":
        if len(raw) < 2:
            sys.stderr.write("wa: --host 需要宿主名\n")
            return 2
        host_name = raw[1]
        raw = raw[2:]

    if not raw:
        sys.stdout.write("wa: 使用 wa guide 查看方法论索引；wa doctor --context 查看状态。\n")
        return 0
    command, rest = raw[0], raw[1:]

    if command == "install":
        return _install(root, host_name)

    if command == "activate":
        canonical, host_cfg = get_host(host_name, root)
        try:
            event = json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            # 输入不可解析属于可恢复异常：空上下文 + 0，不阻断宿主。
            sys.stderr.write(f"wa activate: invalid hook json: {exc}\n")
            return 0
        from .activation import activate
        rc, out, err = activate(event, host_cfg, root)
        if out:
            sys.stdout.buffer.write(out)
        if err:
            sys.stderr.buffer.write(err)
        return rc

    if command == "guide":
        parser = argparse.ArgumentParser(prog="wa guide", add_help=True)
        parser.add_argument("--list", action="store_true")
        parser.add_argument("--section")
        parser.add_argument("--all", action="store_true")
        parser.add_argument("--static", action="store_true",
                            help="只读降级：输出静态索引与未签发状态，不伪装激活")
        parser.add_argument("--out")
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(rest)
        core_sha = guide.current_core_sha(root)
        if args.static:
            sys.stdout.write("未签发 / 结论上限：待核实（只读降级，无本地进程）\n")
            sys.stdout.buffer.write(guide.render_list(root, core_sha))
            return 0
        if args.list:
            if args.json:
                data = guide.routing_sources(root)
                data["core_sha256"] = core_sha
                _emit_json(data)
            else:
                sys.stdout.buffer.write(guide.render_list(root, core_sha))
            return 0
        if args.section:
            try:
                output = guide.render_section(root, args.section, core_sha)
            except KeyError:
                sys.stderr.write(f"未知 section：{args.section}\n")
                return 2
            if args.out:
                Path(args.out).write_bytes(output)
            else:
                sys.stdout.buffer.write(output)
            return 0
        if args.all:
            output = guide.render_all(root, core_sha)
            if not args.out:
                sys.stderr.write("--all 必须配合 --out（仅供人审，不进上下文）\n")
                return 2
            Path(args.out).write_bytes(output)
            sys.stdout.write(f"written: {args.out}\n")
            return 0
        output = guide.render_required(root, core_sha)
        if args.out:
            Path(args.out).write_bytes(output)
        else:
            sys.stdout.buffer.write(output)
        return 0

    if command == "capabilities":
        parser = argparse.ArgumentParser(prog="wa capabilities")
        parser.add_argument("--runtime-manifest")
        args = parser.parse_args(rest)
        manifest = None
        if args.runtime_manifest:
            manifest = json.loads(Path(args.runtime_manifest).read_text(encoding="utf-8-sig"))
        _emit_json(capabilities.probe(root, manifest))
        return 0

    if command == "workspace":
        parser = argparse.ArgumentParser(prog="wa workspace")
        parser.add_argument("--path")
        args = parser.parse_args(rest)
        sys.stdout.write(str(Path(args.path).resolve() if args.path
                              else current_workspace()) + "\n")
        return 0

    if command == "doctor":
        parser = argparse.ArgumentParser(prog="wa doctor")
        parser.add_argument("--context", action="store_true")
        parser.add_argument("--all-hosts", action="store_true")
        parser.add_argument("--no-global-leak", action="store_true")
        parser.add_argument("--global-root")
        parser.add_argument("--check-registry", action="store_true")
        parser.add_argument("--capabilities", action="store_true")
        parser.add_argument("--record-p0")
        parser.add_argument("--state-file")
        args = parser.parse_args(rest)
        rc, report = doctor.run(root, args, Path(args.state_file)
                               if args.state_file else state_file())
        _emit_json(report)
        return rc

    if command == "gate":
        # `wa gate <sub>` 是 phase_gate 的语义入口；只有 init 增加“显式
        # --mode”检查。其余 token 不解析、不重写，stdout/stderr/rc 原样透传。
        if not rest:
            sys.stderr.write("wa gate 需要 phase_gate 子命令\n")
            return 2

        def gate_env():
            env = dict(os.environ)
            env["PYTHONPATH"] = str(root) + (
                os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            return env

        if rest[0] != "init":
            done = subprocess.run(
                [sys.executable, str(root / "scripts" / "phase_gate.py"), *rest],
                cwd=str(Path.cwd()), env=gate_env())
            return done.returncode
        # A3：只检查 --mode 是否由调用方显式提供；默认值仍由上游保持，
        # 但 wa 入口不允许省略。支持 --mode=value，不消费/修改任何其他参数。
        mode_values = {"gated", "autonomous"}
        explicit_mode = None
        for index, token in enumerate(rest[1:]):
            if token == "--mode" and index + 2 <= len(rest) - 1:
                explicit_mode = rest[index + 2]
                break
            if token.startswith("--mode="):
                explicit_mode = token.split("=", 1)[1]
                break
        if explicit_mode is None:
            sys.stderr.write("wa gate init: 必须显式指定 --mode gated|autonomous\n")
            return 2
        if explicit_mode not in mode_values:
            # 交给上游 argparse 产生与直调一致的错误文本，避免 wa 新造契约。
            pass
        done = subprocess.run(
            [sys.executable, str(root / "scripts" / "phase_gate.py"), *rest],
            cwd=str(Path.cwd()), env=gate_env())
        return done.returncode

    if command in {"verdict", "report"}:
        # report 是同义签发入口，不是第二个签发者、也不绕过任何检查。
        p = argparse.ArgumentParser(prog=f"wa {command}")
        p.add_argument("--state", required=True,
                       help="业务 phase-gate 状态 JSON（不是 wa 安装状态）")
        p.add_argument("--findings", required=True)
        p.add_argument("--ledger", required=True)
        p.add_argument("--out", required=True)
        p.add_argument("--collection")
        p.add_argument("--assumptions")
        p.add_argument("--regression")
        p.add_argument("--plan")
        p.add_argument("--atk")
        p.add_argument("--atk-prev")
        p.add_argument("--reviews")
        p.add_argument("--atk-absent-reason")
        p.add_argument("--residual-note")
        p.add_argument("--residual-declaration")
        p.add_argument("--replay-note")
        p.add_argument("--evidence-root")
        p.add_argument("--enforce-attack-coverage", action="store_true")
        p.add_argument("--approver")
        p.add_argument("--approver-evidence")
        p.add_argument("--signature-token")
        p.add_argument("--l2-public-key")
        p.add_argument("--trust-level", choices=["L0", "L1", "L2"])
        p.add_argument("--cwd")
        p.add_argument("--state-file", help="覆盖 wa 受管安装状态路径（测试/隔离用）")
        args = p.parse_args(rest)
        rc, report = verdict_mod.verdict(root, args)
        _emit_json(report)
        return rc

    commands = command_map(root)
    if command in commands:
        script = root / commands[command]["script"]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"]
                                        if env.get("PYTHONPATH") else "")
        # cwd 必须原样继承：脚本路径虽为绝对路径，用户传入的相对输入/输出
        # 仍应相对调用方目录解析，不能因 wa 安装在 marketplace 而改变。
        done = subprocess.run([sys.executable, str(script), *rest],
                              cwd=str(Path.cwd()), env=env)
        return done.returncode

    sys.stderr.write(f"wa: 未知命令 {command}（可用 guide/doctor/verdict/install/activate，"
                     f"或 {A_LAYER_COUNT} 个 A 层脚本名）\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
