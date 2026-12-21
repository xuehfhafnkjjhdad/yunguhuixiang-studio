# -*- coding: utf-8 -*-
"""GitHub 同步脚本：自动拉取最新 / 自动上传最新。

用法：
    python sync.py status                  # 查看本地改动 + 远端最新
    python sync.py pull [branch]           # 拉取远端分支（默认 main）
    python sync.py push "提交说明"          # 提交并推送（默认 upload-main:main）

环境变量：
    PUSH_REF   推送源分支:目标分支，默认 upload-main:main
    GH_REPO    覆盖仓库地址（一般不用）
"""
import os
import re
import subprocess
import sys

REPO = os.environ.get("GH_REPO",
                      "https://github.com/xuehfhafnkjjhdad/yunguhuixiang-studio.git")
PROXY = "https://gh-proxy.com/" + REPO
PUSH_REF = os.environ.get("PUSH_REF", "upload-main:main")
DEFAULT_BRANCH = "main"

# 密钥扫描模式（命中则拒绝提交）；用 [@] 写法避免扫描到本文件自身的模式定义
SECRET_PATTERNS = re.compile(
    r"sk-[A-Za-z0-9]{20,}|api[_-]?key\s*[:=]\s*['\"][A-Za-z0-9]{16,}"
    r"|ghp_[A-Za-z0-9]{30,}|Xingji[@]")

ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")


def run(cmd, check=False):
    p = subprocess.run(cmd, shell=True, cwd=None, env=ENV,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if p.stdout:
        print(p.stdout.rstrip())
    if p.stderr and p.returncode != 0:
        print(p.stderr.rstrip(), file=sys.stderr)
    if check and p.returncode != 0:
        raise SystemExit(p.returncode)
    return p.returncode


def repo_root():
    r = subprocess.run("git rev-parse --show-toplevel", shell=True, env=ENV,
                       capture_output=True, text=True)
    root = r.stdout.strip()
    if not root:
        raise SystemExit("当前目录不在 git 仓库内")
    return root


def status():
    root = repo_root()
    os.chdir(root)
    print("=== 当前分支 ===")
    run("git branch --show-current")
    print("=== 本地改动 ===")
    code = run("git status --short")
    if code != 0:
        pass
    print("=== 远端最新提交（main） ===")
    run(f'git ls-remote {PROXY} refs/heads/{DEFAULT_BRANCH}')
    return 0


def pull(branch=DEFAULT_BRANCH):
    root = repo_root()
    os.chdir(root)
    # 拉到远端跟踪引用（refs/remotes/kghx/<branch>），不覆盖本地分支，
    # 避免本地历史与远端不同时的 non-fast-forward 冲突。
    remote_ref = f"refs/remotes/kghx/{branch}"
    for src, label in ((PROXY, "gh-proxy 代理"), (REPO, "直连")):
        print(f"== 拉取 {branch}（{label}）==")
        code = run(f'git fetch "{src}" "+refs/heads/{branch}:{remote_ref}"')
        if code == 0:
            print(f"✓ 已拉取到 {remote_ref}（本地 {branch} 分支未改动）")
            print("  查看差异：git diff HEAD " + remote_ref.replace("refs/remotes/", ""))
            print("  合并：    git merge " + remote_ref.replace("refs/remotes/", ""))
            return 0
        print(f"  {label} 失败，尝试下一种…")
    print("✗ 拉取失败：请检查网络或代理")
    return 1


def push(message):
    root = repo_root()
    os.chdir(root)
    run("git add -A")
    # 密钥扫描
    diff = subprocess.run("git diff --cached", shell=True, env=ENV,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout
    hits = SECRET_PATTERNS.findall(diff)
    if hits:
        print(f"✗ 检出疑似密钥，已中止提交：{set(hits)}")
        print("  请先移除敏感信息再推送。")
        return 2
    # 无改动则跳过
    if not diff.strip():
        print("没有可提交的改动。")
        return 0
    print(f"== 提交：{message} ==")
    if run(f'git commit -m "{message}"') != 0:
        print("✗ 提交失败（可能无改动）")
        return 1
    # 推送：直连优先（GCM 已存有效凭据），重试 3 次
    for i in range(1, 4):
        print(f"== 推送 {PUSH_REF}（第 {i} 次）==")
        code = run(f'git push {REPO} {PUSH_REF}')
        if code == 0:
            print("✓ 推送成功")
            return 0
        print("  推送失败（网络抖动？），稍后重试…")
    print("✗ 推送多次失败：网络受限。可挂代理后重试，或稍后再试。")
    return 1


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 0
    cmd = sys.argv[1].lower()
    if cmd == "status":
        return status()
    if cmd == "pull":
        branch = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_BRANCH
        return pull(branch)
    if cmd == "push":
        msg = sys.argv[2] if len(sys.argv) > 2 else "chore: 同步更新"
        return push(msg)
    print(f"未知命令：{cmd}")
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())