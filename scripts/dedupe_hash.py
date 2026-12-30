#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 SHA-256 给 Release 资产去重：内容完全相同的 FPK 只保留一份，其余直接删除。

- 优先用 GitHub 返回的 digest（sha256:...），缺失时才回落到下载计算
- 保留优先级：文档（README/index.html）里还在引用 > 版本号更高 > 文件名排序靠前
- 每组至少保留一份，绝不删成空

用法:
  python3 scripts/dedupe_hash.py --mode dry-run
  python3 scripts/dedupe_hash.py --mode apply
环境: GH_TOKEN / GITHUB_TOKEN, GH_REPO
"""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request

REPO = os.environ.get("GH_REPO") or os.environ.get("REPO") or "wkz503/FNOS-NAS"
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
API = "https://api.github.com"
UA = "fnos-dedupe/1.0"
REPORT = "dedupe-report.md"
DOCS = ("README.md", "index.html")


def api(url, method="GET", body=None, raw=False):
    url = url if url.startswith("http") else API + url
    headers = {"Authorization": "Bearer " + TOKEN,
               "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": UA}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                payload = r.read()
                if raw:
                    return payload
                return json.loads(payload.decode() or "{}")
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "ignore")[:300]
            if e.code in (500, 502, 503, 504) and attempt < 3:
                time.sleep(3 * (attempt + 1))
                continue
            raise RuntimeError("%s %s -> %s %s" % (method, url, e.code, msg)) from None
        except Exception:
            if attempt < 3:
                time.sleep(3 * (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def fmt(b):
    b = b or 0
    if b >= 1024 ** 3:
        return "%.2fGB" % (b / 1024 ** 3)
    if b >= 1024 ** 2:
        return "%.1fMB" % (b / 1024 ** 2)
    if b >= 1024:
        return "%.0fKB" % (b / 1024)
    return "%dB" % b


def all_assets():
    rels = api("/repos/%s/releases?per_page=100" % REPO)
    out = []
    for rel in rels:
        page = 1
        while True:
            batch = api("/repos/%s/releases/%s/assets?per_page=100&page=%d" % (REPO, rel["id"], page))
            if not batch:
                break
            for a in batch:
                a["_tag"] = rel.get("tag_name") or ""
            out += batch
            page += 1
    return out


def download_sha256(asset, dest):
    h = hashlib.sha256()
    headers = {"Authorization": "Bearer " + TOKEN,
               "Accept": "application/octet-stream",
               "User-Agent": UA}
    req = urllib.request.Request(asset["url"], headers=headers)
    with urllib.request.urlopen(req, timeout=600) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            f.write(chunk)
    return h.hexdigest()


def version_key(name):
    nums = re.findall(r"\d+", re.sub(r"\.fpk$", "", name, flags=re.I))
    nums = [int(n) for n in nums[:4]]
    while len(nums) < 4:
        nums.append(-1)
    return tuple(nums)


def doc_refs():
    refs = set()
    for fn in DOCS:
        if not os.path.exists(fn):
            continue
        try:
            txt = open(fn, encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        refs |= set(re.findall(r"[\w.+\-]+\.fpk", txt))
    return refs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["dry-run", "apply"], default="dry-run")
    args = ap.parse_args()

    if not TOKEN:
        sys.exit("缺少 GH_TOKEN / GITHUB_TOKEN")

    assets = all_assets()
    print("资产 %d 个" % len(assets))

    refs = doc_refs()
    print("文档引用 %d 个文件名" % len(refs))

    sha_map = {}
    from_digest = from_download = 0
    tmpdir = tempfile.mkdtemp()
    for i, a in enumerate(assets, 1):
        d = (a.get("digest") or "")
        sha = d.split(":", 1)[1].lower() if d.lower().startswith("sha256:") else ""
        if sha:
            from_digest += 1
        else:
            dest = os.path.join(tmpdir, "a.bin")
            try:
                sha = download_sha256(a, dest)
                from_download += 1
            except Exception as e:
                print("[跳过] %s 哈希失败: %s" % (a["name"], e), file=sys.stderr)
                sha = ""
            finally:
                if os.path.exists(dest):
                    os.remove(dest)
        if not sha:
            continue
        sha_map.setdefault(sha, []).append(a)
        if i % 200 == 0:
            print("已处理 %d/%d" % (i, len(assets)))

    groups = {k: v for k, v in sha_map.items() if len(v) > 1}
    to_delete = []
    rows = []
    for sha, items in groups.items():
        items = sorted(items, key=lambda a: (0 if a["name"] in refs else 1,
                                            tuple(-x for x in version_key(a["name"])),
                                            a["name"]))
        keep = items[0]
        to_delete += items[1:]
        rows.append((keep, items[1:], sha))
    rows.sort(key=lambda r: -r[0].get("size", 0))
    total = sum(a.get("size", 0) for a in to_delete)

    print("重复组 %d 组 / 可删 %d 个 / %s" % (len(rows), len(to_delete), fmt(total)))
    print("哈希来源：digest %d 个，下载计算 %d 个" % (from_digest, from_download))

    lines = ["# FPK 哈希去重报告（%s）" % args.mode, "",
             "- 仓库：`%s`" % REPO,
             "- 资产总数：%d 个" % len(assets),
             "- 哈希来源：digest %d 个 / 下载计算 %d 个" % (from_digest, from_download),
             "- 内容重复：%d 组，待删除 %d 个（合计 %s）" % (len(rows), len(to_delete), fmt(total)), ""]
    if rows:
        lines += ["| 保留 | 删除 | SHA256 | 单份体积 |", "|---|---|---|---|"]
        for keep, dups, sha in rows[:500]:
            lines.append("| %s | %s | `%s…` | %s |" % (
                keep["name"], "<br>".join(a["name"] for a in dups), sha[:16], fmt(keep.get("size"))))
        if len(rows) > 500:
            lines.append("| … 其余 %d 组省略 | | | |" % (len(rows) - 500))
        lines.append("")

    if args.mode == "dry-run":
        open(REPORT, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        print("dry-run 结束，未删除任何资产")
        return

    done, failed = 0, []
    for a in to_delete:
        try:
            api("/repos/%s/releases/assets/%s" % (REPO, a["id"]), method="DELETE")
            done += 1
            print("已删除 %s（%s）" % (a["name"], fmt(a.get("size"))))
        except Exception as e:
            failed.append((a["name"], str(e)))
            print("[失败] %s %s" % (a["name"], e), file=sys.stderr)

    lines += ["", "## 结果", "", "- 已删除：%d 个（释放 %s）" % (done, fmt(total)),
              "- 失败：%d 个" % len(failed)]
    for n, e in failed[:200]:
        lines.append("- %s：%s" % (n, e))
    open(REPORT, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("完成：删除 %d，失败 %d" % (done, len(failed)))
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
