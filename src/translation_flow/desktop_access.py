"""Explicit desktop login and pre-start checks; never reads media or auth files."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

from .cancellation import CancellableProvider, TranslationCancelled
from .codex_runtime import resolve_codex_executable
from .diagnostics import inspect_environment
from .translation.api_providers import create_api_provider
from .translation.pipeline import retry_request, validate_cache_path
from .translation.codex_provider import CodexProvider, cli_environment, codex_status, NO_WINDOW


def login_codex():
    executable = resolve_codex_executable()
    if not executable:
        return codex_status()
    try:
        # Official browser OAuth. Never copy its output (URLs/tokens) into UI logs.
        result = subprocess.run([executable, "login"], env=cli_environment(),
                                capture_output=True, timeout=180, creationflags=NO_WINDOW)
        if result.returncode:
            return {"status": "unavailable", "message": "登录未完成。请重新点击登录，在官方浏览器页面完成授权。"}
        return codex_status(executable=executable)
    except subprocess.TimeoutExpired:
        return {"status": "unavailable", "message": "等待登录超时。若已在浏览器完成，请点击重新检测。"}
    except OSError:
        return {"status": "unavailable", "message": "无法启动登录程序。请先重新检测本机 Codex。"}


def _check_output(mode, output_dir):
    output = Path(output_dir).resolve()
    if mode in ("video", "full", "srt", "translation_sr"):
        folder, job_prefix, cache = (".srt-translation", "srt-", "cache") if mode == "srt" else (".translation-flow", "job-", "translations")
        validate_cache_path(output / folder / (job_prefix + "0" * 32) / cache)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=output):
        pass
    return output


def _guidance(missing):
    hints = []
    if "codex_cli" in missing:
        hints.append("按安装说明配置 Codex 后重新检测。")
    if any(name == "jasna" or name.startswith("TensorRT:") for name in missing):
        hints.append("检查 Jasna 程序和配套 TensorRT 引擎是否放在同一套安装目录。")
    if set(missing).intersection({"whisper", "whisper_model", "transcribe_a"}):
        hints.append("检查主识别程序和所选 Whisper 模型。")
    if set(missing).intersection({"faster_python", "faster_model", "transcribe_c"}):
        hints.append("补齐辅助识别环境，或在新任务中取消辅助识别。")
    if missing:
        hints.append("在设置的“模型与本地工具”中修正路径后重新检测。")
    return "".join(hints)


def support_summary(*, mode, provider, output_dir=None, **settings):
    """Allowlist fields for a shareable report. Never include command output or exceptions."""
    report = inspect_environment(mode=mode, provider=provider, **settings)
    missing = [item["name"] for item in report["checks"] if not item["present"]]
    lines = [f"翻译流 · {mode} · Python {sys.version_info.major}.{sys.version_info.minor} 已启动"]
    if report.get("asr_a_model"):
        lines.append(f"识别 {report['asr_a_model']} / {report['asr_mode']}")
    if missing:
        lines.extend(["缺少组件 " + "、".join(missing), _guidance(missing)])
    else:
        lines.append("所需文件路径齐全。")
    for item in report["checks"]:
        if item["name"] not in ("ffmpeg", "ffprobe") or not item["present"]:
            continue
        try:
            result = subprocess.run([item["path"], "-version"], timeout=5, creationflags=NO_WINDOW,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            ok = result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        lines.append(item["name"] + (" 可启动" if ok else " 启动失败，请检查工具目录和运行库。"))
    if output_dir:
        try:
            output = _check_output(mode, output_dir)
        except ValueError:
            lines.append("输出路径过长，请选较浅的目录后复查。")
        except OSError:
            lines.append("保存位置无法写入，请检查磁盘空间、路径和权限后复查。")
        else:
            try:
                free = shutil.disk_usage(output).free
                lines.append(f"保存位置可写，剩余 {free / 2**30:.1f} GiB。")
            except OSError:
                lines.append("保存位置可写，剩余空间未知。")
    else:
        lines.append("未指定保存位置，未检查写入权限。")
    lines.extend(report["warnings"])
    lines.append("未检查登录、服务响应、GPU 和实际处理。")
    return {"status": "diagnostic", "service_tested": False, "message": "\n".join(lines)}


def check_readiness(*, mode, provider, tools=None, model=None, endpoint=None,
                    max_output_tokens=None, api_key="", probe=False, jasna=None, asr_a_model="large-v3-turbo",
                    output_dir=None, asr_mode="a_c", progress_callback=None, cancelled=None):
    if output_dir is not None:
        try:
            _check_output(mode, output_dir)
        except (OSError, ValueError) as exc:
            return {"checks": [], "service_tested": False, "status": "blocked",
                    "message": "保存位置不可用，尚未开始处理文件：" + str(exc)}
    report = inspect_environment(mode=mode, provider=provider, tools=tools, jasna=jasna,
                                 asr_a_model=asr_a_model, asr_mode=asr_mode)
    report["service_tested"] = False
    missing = [item["name"] for item in report["checks"] if not item["present"]]
    if missing:
        report.update(status="blocked", message="缺少本地工具：" + "、".join(missing) + "。" + _guidance(missing))
        return report
    if mode in ("repackage", "picture", "sr"):
        report.update(status="ready", message="本地封装工具已找到；不需要登录或翻译服务。")
        return report
    if provider == "codex":
        status = codex_status()
        if status["status"] != "available":
            report.update(status="blocked", message=status["message"])
            return report
    elif not api_key.strip():
        report.update(status="blocked", message="请填写所选翻译服务的 API Key。")
        return report
    if not probe:
        report.update(status="ready", message="本地条件检查通过；尚未测试服务响应。")
        return report
    try:
        if provider == "codex":
            with tempfile.TemporaryDirectory(prefix="translation-access-") as audit:
                client = CodexProvider(audit_dir=audit, timeout=60, cancelled=cancelled)
                if cancelled:
                    client = CancellableProvider(client, cancelled)
                response = retry_request(
                    client, lambda: client.chat(
                        [{"role": "system", "content": "Connection test only. Reply with OK."}],
                        model="cli-default", temperature=0),
                    retries=2, stage="preflight", progress_callback=progress_callback)
                if not response.strip():
                    raise ValueError("服务返回空响应")
        else:
            client = create_api_provider(provider, api_key, model=model, endpoint=endpoint,
                                         max_output_tokens=max_output_tokens, timeout=45)
            if cancelled:
                client = CancellableProvider(client, cancelled)
            retry_request(client, client.check_connection, retries=2, stage="preflight",
                          progress_callback=progress_callback)
    except TranslationCancelled:
        report.update(status="cancelled", message="已取消检查，尚未开始处理文件。")
        return report
    except Exception as exc:
        detail = str(exc)
        if api_key:
            detail = detail.replace(api_key, "[已隐藏]")
        if '可能已计费' not in detail and ('超时' in detail or 'timeout' in detail.lower()):
            detail = '连接检查超时。请检查网络或稍后重试；这不代表未登录。'
        report.update(status="blocked", message="服务检查未通过，尚未开始处理文件：" + detail[:400])
        return report
    report.update(status="ready", service_tested=True,
                  scope="已检查本地路径、所需登录及固定测试词响应。未验证真实媒体、字幕质量或后续服务稳定性。",
                  message="本地工具和本次服务请求检查通过，准备开始。检查不保证后续网络或额度始终可用。")
    return report


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="桌面登录和开始前检查")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--login", action="store_true")
    actions.add_argument("--check", action="store_true")
    actions.add_argument("--support", action="store_true", help="生成脱敏诊断，仅在本机检查，不调用翻译服务")
    parser.add_argument("--mode", choices=("video", "srt", "full", "picture", "repackage", "sr", "translation_sr"), default="srt")
    parser.add_argument("--provider", default="codex")
    parser.add_argument("--tool-root")
    parser.add_argument("--output-dir")
    parser.add_argument("--jasna")
    parser.add_argument("--asr-a-model", default="large-v3-turbo", choices=("large-v3", "large-v3-turbo"))
    parser.add_argument("--asr-mode", default="a_c", choices=("a_c", "a_only"))
    parser.add_argument("--model")
    parser.add_argument("--endpoint")
    parser.add_argument("--max-output-tokens", type=int)
    parser.add_argument("--probe", action="store_true", help="用户确认后才发送固定测试词，消耗少量服务额度")
    parser.add_argument("--watch-window", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    api_key = os.environ.pop("SUBTITLE_API_KEY", "")
    stop = threading.Event()

    def watch_window():
        # Windows may write a UTF-8 preamble when opening the pipe.
        # CancelReadiness closes the pipe. Only EOF signals cancellation.
        try:
            fd = sys.stdin.fileno()
            while os.read(fd, 64):
                pass
        finally:
            stop.set()

    def notify(item):
        if args.watch_window and item.get("state") == "waiting":
            threading.Thread(target=watch_window, daemon=True).start()
        print(json.dumps(item), file=sys.stderr, flush=True)

    if args.support:
        result = support_summary(mode=args.mode, provider=args.provider, tools=args.tool_root, jasna=args.jasna,
                                 asr_a_model=args.asr_a_model, asr_mode=args.asr_mode, output_dir=args.output_dir)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    result = login_codex() if args.login else check_readiness(
        mode=args.mode, provider=args.provider, tools=args.tool_root, model=args.model,
        jasna=args.jasna, asr_a_model=args.asr_a_model, asr_mode=args.asr_mode, output_dir=args.output_dir,
        endpoint=args.endpoint, max_output_tokens=args.max_output_tokens, api_key=api_key, probe=args.probe,
        progress_callback=notify, cancelled=stop.is_set if args.watch_window else None)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
