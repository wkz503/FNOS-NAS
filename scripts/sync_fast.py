#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""加速包装：完全复用 sync_fpk.py 的同步逻辑，但上传后不再全量重列资产。

原因：sync_fpk.py 每上传一个包都会调用 current_assets() 把上千个资产重新拉一遍
（1217 个资产 = 13 次分页请求），一轮 336 个包就是 4000+ 次请求，会打满
GITHUB_TOKEN 每小时 1000 次的上限。这里把上传接口返回的资产对象缓存下来：
第一次 current_assets() 照常真实列举，之后直接用本次上传的返回结果做校验。

用法与 sync_fpk.py 完全一致：
  python3 scripts/sync_fast.py --mode apply --batch 0 --batches 1 --add-new
"""
import importlib.util
import os

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("sync_fpk", os.path.join(HERE, "sync_fpk.py"))
sf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sf)

_orig_api = sf.api
_orig_assets = sf.current_assets
_uploaded = {}
_calls = {"n": 0}


def api(path, method="GET", data=None, raw=False, upload_file=None):
    res = _orig_api(path, method=method, data=data, raw=raw, upload_file=upload_file)
    if method == "POST" and "uploads.github.com" in str(path) and isinstance(res, dict):
        name = res.get("name")
        if name:
            _uploaded[name] = {"name": name, "size": res.get("size") or 0, "id": res.get("id")}
    return res


def current_assets():
    _calls["n"] += 1
    if _calls["n"] == 1:
        return _orig_assets()
    return None, list(_uploaded.values())


sf.api = api
sf.current_assets = current_assets
sf.main()
