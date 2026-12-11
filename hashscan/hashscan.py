#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""hashscan - 文件 Hash 去重客户端：扫描本地文件、上传 hash，服务端返回重复的 hash。

功能说明：
  扫描一个目录，对每个文件算 hash，上传到服务端的指定项目；同一个项目里 hash
  已存在的文件就是重复文件。重复判断以 hash 为准，路径只作定位信息：
  同一文件重复扫描（路径相同）不算重复，是“已入库”，不再列出、不再移动；
  文件夹整体换盘符/改路径搬移后重扫（旧路径已不存在、相对路径相同）也不算
  重复，只更新库里的路径；只有内容相同、路径不同的两个文件才算真重复。
  导入且取重：扫描上传的同时，把重复文件移到目标文件夹的子文件夹 duplicates。
  移动前先列出清单、让你输入 y 确认，确认后才移动。
  自体去重：同一批扫描里内容相同、路径不同的文件也算重复，只保留第一个，
  其余的一起移到重复文件夹；同一文件在本批里出现两次（不算重复）。
  扫描默认跳过任何名为 duplicates 的子文件夹（那是上次移走的重复文件，
  再扫会自己和自己重复）。

  重复文件夹默认是目标文件夹的子文件夹 duplicates（可用 --dup-dir 改）。
  zip 支持：递归发现目录内全部 .zip，逐个遍历成员流式算 hash（不解压落盘），
  成员以「zip路径/成员名」记录，与普通文件一并去重判定；嵌套 zip 递归展开
  （深度上限 3，单层嵌套包上限 256MB）；zip 本身不再作为普通文件算 hash。
  zip 内重复成员只报告、不移动（不能单独移出成员）。加密/损坏成员跳过并计数。

  只算文件头部 hash（加快速度）：
    默认只取每个文件开头 1MB 的内容算 SHA-256，小于 1MB 的文件取全部。
    速度快，但如果两个文件头部相同而后面不同，会被误判为重复——所以模式 2
    移动重复文件前，一定要先看清确认清单。头部大小可用 --head-size 改（单位 MB）。

用法：
  hashscan.py scan [目录] [--project <项目名>]
                   [--dup-dir <文件夹>] [--head-size <MB>]
  hashscan.py list
  hashscan.py stats <项目名>
  hashscan.py delete <项目名>
  hashscan.py --help

示例：
  python hashscan.py scan D:\照片 --project 照片库
  python hashscan.py scan D:\备份 --project 照片库 --dup-dir D:\重复文件
  python hashscan.py scan D:\视频 --project 视频库 --head-size 2
  python hashscan.py list
  python hashscan.py stats 照片库
  python hashscan.py delete 旧照片库

直接运行 hashscan.py（不带参数）就进扫描，一共两步，带步骤序号：
  步骤 1/2：输入一个要扫描的目录路径（输错了会让你重新输入，不会直接退出）。
  步骤 2/2：选项目（对照哪个库）——先列出已有项目，输入序号选用，
    上次用过的项目直接按 Enter 选用，也可以输入新项目名新建。
然后扫描上传，重复文件（和库重复 + 本批内重复）列出清单、输入 y 确认后
移到目标文件夹的子文件夹 duplicates。扫描时显示进度条（已扫多少/共多少、
百分比），不用装 tqdm。
头部大小等额外配置只在首次运行时问一次，存进配置文件 config.json，
以后直接用；不喜欢就删除配置文件，下次运行会重新问。
模式 2 的重复文件夹默认是目标文件夹的子文件夹 duplicates，不再追问，
可用 --dup-dir 改。命令行给了参数的直接用，不再追问。
鉴权：第一次运行时直接问你要 lightapi 的令牌，把浏览器里 lightapi 页面的
地址整个粘贴过来就行（带 ?token= 的那串），自动验证，通过后自动保存，
以后不用再输。也可以事先设环境变量 HASHSCAN_TOKEN。
直接双击运行：结束后停在完成提示、按 Enter 再退出，窗口不会一闪而过；
正常完成和出错都能在屏幕上看到，分得清。项目列表在后台预取，输入路径时不卡网络。
只用标准库，在哪台电脑上运行，就扫描哪台电脑上的文件。
本地缓存：扫描结果（路径、大小、修改时间、hash）存在配置文件同目录的
cache.json；下次扫描时文件没改动（大小 + 修改时间一致）就直接复用缓存的
hash，不重新读文件。上传失败也不丢扫描结果，下次重跑只扫新增/改动的文件。
不想要缓存就删除 cache.json。
中断续跑：扫描中每 30 秒或每 200 个文件把已算 hash 原子写回本地缓存
（临时文件+替换，崩溃不损坏旧缓存）；Ctrl+C 中断也会先保存。重跑自动跳过
已处理且未变化的文件（路径+大小+mtime，zip 成员另含成员大小/CRC），
文件变化自动失效重算。完成后缓存保留供下次增量扫描，删除 cache.json 即清。
"""
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import io
from datetime import datetime

BASE_URLS = [
    "https://app.shoc4.zin7.de/web/lightapi/hashscan",
    "https://debi4.zin7.de/web/lightapi/hashscan",
]
BASE_URL = BASE_URLS[0]  # 默认 shoc4 直连，debi 转发仅作备选（shoc4 不通才换）
TOKEN_FILE = os.path.expanduser("~/.config/hashscan/token")
CHUNK = 1024 * 1024
DEFAULT_HEAD_MB = 1.0


def _extract_token(text):
    """从输入里取 token：可直接粘贴 lightapi 页面的地址（含 ?token=），也可只贴 token 本身。"""
    text = (text or "").strip()
    if not text:
        return ""
    if "token=" in text:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(text).query)
        vals = qs.get("token") or []
        if vals:
            return vals[0].strip()
        # URL 里没解析到时，用 token= 后面到 & 或结尾的那段
        tail = text.split("token=", 1)[1]
        return tail.split("&")[0].strip()
    return text



def _probe_base(base, tok, timeout=8):
    """探一条线路：请求项目列表第一条，拿到含 items 的 JSON 才算通。"""
    url = base + "/records/hash_projects?perPage=1&token=" + urllib.parse.quote(tok)
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return isinstance(data, dict) and "items" in data
    except Exception:
        return False


def _pick_fastest_base(tok):
    """默认 shoc4 直连，shoc4 不通才换 debi 转发；
    都不通则保持 shoc4（后续请求会给出具体错误）。探活本身出错不影响启动。"""
    global BASE_URL
    try:
        return _pick_fastest_base_inner(tok)
    except Exception:
        return BASE_URL


def _pick_fastest_base_inner(tok):
    # 默认 shoc4 直连：先探 shoc4，通就用它；不通才探 debi 转发作备选。
    global BASE_URL
    for b in BASE_URLS:
        if _probe_base(b, tok):
            BASE_URL = b
            return b
    BASE_URL = BASE_URLS[0]
    return BASE_URL

def _validate_token(tok):
    """拿这个 token 实际请求一次 lightapi，拿到 JSON 数据（含 items）才算有效。
    只看 200 不行：无效 token 会被重定向到登录页（也是 200，但返回 HTML）。"""
    for base in BASE_URLS:
        if _probe_base(base, tok, timeout=15):
            return True
    return False


def _save_token(tok):
    try:
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write(tok)
        return True
    except OSError as e:
        print("保存令牌失败（%s），本次只用这一次，下次还要再输。" % e)
        return False


CONFIG_FILE = os.path.join(os.path.dirname(TOKEN_FILE), "config.json")


def _load_config():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_config(cfg):
    try:
        os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except OSError:
        return False


# 本地扫描缓存：存 path -> {hash, size, mtime, head_mb}，避免一次上传失败后
# 下次重跑又要把全部文件重新读一遍算 hash。命中条件是 size + mtime + head_mb
# 都一致（文件没动过），只读文件头算 hash 本来就快，但 2763 个文件重读一遍
# 仍要不少时间；缓存命中后只做 stat，不读文件内容。缓存与 token 同目录。
CACHE_FILE = os.path.join(os.path.dirname(TOKEN_FILE), "cache.json")
UPLOAD_STATE_FILE = os.path.join(os.path.dirname(TOKEN_FILE), "upload_state.json")


def _load_cache():
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            c = json.load(f)
            return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache):
    """原子写缓存：先写同目录临时文件、fsync，再 os.replace 替换，
    中断/崩溃不会留下半截损坏的 cache.json。"""
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        tmp = CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CACHE_FILE)
        return True
    except OSError:
        return False


def _save_upload_state(state):
    """断点续传状态：上传开始前落盘（项目、根目录、待传新增/搬移条目、
    已传计数），每批成功后更新；失败不再等用户按 Enter 才继续——本轮
    内自动重试，实在传不完也只退出，下次重跑直接续传剩余批次，
    不再重新扫描。原子写，与 _save_cache 同款。"""
    try:
        os.makedirs(os.path.dirname(UPLOAD_STATE_FILE), exist_ok=True)
        tmp = UPLOAD_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, UPLOAD_STATE_FILE)
        return True
    except OSError:
        return False


def _load_upload_state():
    try:
        with open(UPLOAD_STATE_FILE, "r", encoding="utf-8") as f:
            s = json.load(f)
            return s if isinstance(s, dict) else None
    except (OSError, ValueError):
        return None


def _clear_upload_state():
    try:
        os.remove(UPLOAD_STATE_FILE)
    except OSError:
        pass


def _ensure_head_mb(cfg):
    """头部大小只在首次运行时问一次，存进配置文件；以后直接用。
    不喜欢就删除配置文件，下次运行会重新问。"""
    v = cfg.get("head_mb")
    try:
        v = float(v)
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    print("第一次使用，先设置一次配置（以后不再问；不喜欢就删除配置文件重新设置）。")
    print("配置文件：%s" % CONFIG_FILE)
    s = _ask("头部取多少 MB（默认 1，小于 1MB 的文件取全部）[1]：", "1")
    if s is None:
        return None
    try:
        v = float(s)
        if v <= 0:
            raise ValueError
    except (TypeError, ValueError):
        print("头部大小无效，用默认 1 MB。")
        v = DEFAULT_HEAD_MB
    cfg["head_mb"] = v
    _save_config(cfg)
    return v


def _show_progress(done, total):
    """内置进度条（不用装 tqdm）：扫描中： 1234/5678 [##########----------] 21%"""
    if total <= 0:
        return
    pct = done * 100 // total
    bar_len = 30
    filled = pct * bar_len // 100
    bar = "#" * filled + "-" * (bar_len - filled)
    print("\r扫描中：%d/%d [%s] %d%%" % (done, total, bar, pct), end="", flush=True)


ZIP_MAX_DEPTH = 3
NESTED_ZIP_MAX = 256 * 1024 * 1024

def _is_zip(name):
    return name.lower().endswith(".zip")

def _norm_path(p):
    """路径归一化（只用于比较，不改记录原文）：分隔符统一为 /，大小写折叠，
    去掉末尾斜杠。Windows 上同一文件的不同写法（大小写、/ 与 \\ 混用）归一后相等。"""
    p = (p or "").replace("\\", "/")
    p = os.path.normpath(p).replace("\\", "/")
    if os.name == "nt":
        p = p.lower()
    else:
        p = os.path.normcase(p)
    return p.rstrip("/") or p


def _canon_root(root):
    """扫描根的规范形式：绝对路径 + 解析符号链接 + 归一化。同一文件夹用
    不同写法（大小写、末尾斜杠）输入时仍认作同一个根。"""
    try:
        r = os.path.realpath(os.path.abspath(root))
    except OSError:
        r = os.path.abspath(root)
    return _norm_path(r)


def _scan_roots(cfg):
    roots = cfg.get("scan_roots")
    return roots if isinstance(roots, dict) else {}


def _record_scan_root(cfg, project, root):
    """记下这个项目已索引过的扫描根（只记根路径，不记文件清单），
    下次重扫同一文件夹、或文件夹搬家后重扫时用来认出“老文件”。"""
    roots = _scan_roots(cfg)
    lst = roots.get(project)
    if not isinstance(lst, list):
        lst = []
    canon = _canon_root(root)
    if canon not in lst:
        lst.append(canon)
    roots[project] = lst
    cfg["scan_roots"] = roots


def _is_relocated(local_path, root, kind, zip_path, member, stored_path, old_roots,
                  digest=None, cache_norm=None):
    """判断本地文件是不是库里那条记录搬了家（换盘符/改路径）：
    库里存的路径恰好就是某个旧根下的同一相对路径、且那个旧位置的文件
    已不在（旧根没了，或旧文件被移走了）=> 同一文件搬了家，不是重复。
    原文件还在（旧位置能找到），或同一内容还活在别的已索引位置，
    => 两份都在，是真复制，不算搬移。"""
    if not stored_path or not old_roots:
        return False
    if kind == "zip":
        rel = os.path.relpath(zip_path, root)
        suffix = "/" + (member or "")
    else:
        rel = os.path.relpath(local_path, root)
        suffix = ""
    matched_dead = False
    for old in old_roots:
        if _norm_path(old) == _canon_root(root):
            continue
        cand = os.path.join(old, rel) + suffix
        if _norm_path(cand) == _norm_path(stored_path):
            # 找到库里那条的旧位置：原文件还在不在？
            if os.path.exists(os.path.join(old, rel)):
                return False
            matched_dead = True
            continue
        # 同一相对位置在别的已索引根下还活着吗？活着且内容相同 => 是复制
        other_file = os.path.join(old, rel)
        if os.path.exists(other_file):
            if cache_norm is not None:
                ent = cache_norm.get(_norm_path(other_file + suffix))
                if ent and digest and ent.get("hash") == digest:
                    return False
                # 缓存里没有这条、或内容不同：不能断定是复制，继续看别的根
            else:
                return False
    return matched_dead


def _classify_vs_library(firsts, existing, root, old_roots, cache_norm=None):
    """本批首次出现的条目逐个对照库里记录，分四类：
    - 已入库：库里路径与本地路径归一后相同 => 同一文件重扫，不是重复
    - 已搬移：库里路径是旧根下的同一相对路径、且旧位置的文件已不在 => 同一文件
      换盘符/改路径搬了家，不是重复，只需更新库里的路径（原文件还在则不算搬移）
    - 与库重复：内容相同、路径不同、又不是搬移 => 真重复
    - 新增：库里没有
    返回 (new_entries, dups_lib, already_count, repath_entries)；
    repath_entries 是待更新路径的记录（带 update_path 标记）。"""
    new_entries, dups_lib, repath = [], [], []
    already = 0
    for e in firsts:
        h = e["hash"]
        if h not in existing:
            new_entries.append(e)
            continue
        stored_path = (existing[h] or {}).get("path", "")
        kind = e.get("_kind", "file")
        if _norm_path(e["path"]) == _norm_path(stored_path):
            already += 1
        elif _is_relocated(e["path"], root, kind, e.get("_zip_path"),
                           e.get("_member"), stored_path, old_roots,
                           digest=h, cache_norm=cache_norm):
            already += 1
            repath.append({"hash": h, "path": e["path"],
                           "size": e.get("size"), "mtime": e.get("mtime"),
                           "head_mb": e.get("head_mb"), "update_path": True})
        else:
            dups_lib.append((h, e["path"], stored_path, kind))
    return new_entries, dups_lib, already, repath


def _collect_files(root, dup_abs):
    """收集扫描项：普通文件 + 全部 .zip 的成员（递归发现 zip、遍历成员，不解压）。
    返回 (items, zip_errors)；item 为 dict：kind=file|zip，path 为记录路径
    （zip 成员为 zip路径/成员名），size 为成员解压后大小。"""
    items, errors = [], []
    if os.path.isfile(root) and _is_zip(root):
        _collect_zip(root, root, 0, items, errors)
        return items, errors
    for dirpath, dirnames, filenames in os.walk(root):
        adir = os.path.abspath(dirpath)
        if dup_abs and (_norm_path(adir) == _norm_path(dup_abs)
                        or _norm_path(adir).startswith(_norm_path(dup_abs) + "/")):
            dirnames[:] = []
            continue
        if dup_abs:
            for d in list(dirnames):
                if _norm_path(os.path.join(dirpath, d)) == _norm_path(dup_abs):
                    dirnames.remove(d)
        # 上次移走的重复文件住在名为 duplicates 的子文件夹里：不管它在哪一层，
        # 默认都不扫，否则下次扫描会把已移走的文件再报一遍重复（自己和自己重复）。
        for d in list(dirnames):
            if d.lower() == "duplicates":
                dirnames.remove(d)
        dirnames.sort()
        for fn in sorted(filenames):
            fpath = os.path.join(dirpath, fn)
            if os.path.islink(fpath):
                continue
            if _is_zip(fn):
                _collect_zip(fpath, fpath, 0, items, errors)
            else:
                items.append({"kind": "file", "path": fpath})
    return items, errors

def _collect_zip(zip_path, display_prefix, depth, items, errors, data=None, chain=()):
    """遍历一个 zip 的成员登记扫描项；嵌套 zip 递归（内存展开，不落盘）。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data) if data is not None else zip_path)
    except Exception as e:
        errors.append((display_prefix, "zip 打不开：%s" % e))
        return
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            disp = display_prefix + "/" + info.filename
            if _is_zip(info.filename) and depth < ZIP_MAX_DEPTH:
                if info.file_size > NESTED_ZIP_MAX:
                    errors.append((disp, "嵌套 zip 超过 256MB，跳过"))
                    continue
                try:
                    inner = zf.read(info)
                except Exception as e:
                    errors.append((disp, "嵌套 zip 读不出（加密/损坏）：%s" % e))
                    continue
                _collect_zip(zip_path, disp, depth + 1, items, errors, data=inner, chain=chain + (info.filename,))
                continue
            items.append({"kind": "zip", "path": disp, "zip_path": zip_path,
                          "member": info.filename, "size": info.file_size,
                          "crc": info.CRC, "depth": depth,
                          "chain": chain})

def _token():
    tok = os.environ.get("HASHSCAN_TOKEN", "").strip()
    if tok:
        return tok
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            tok = f.read().strip()
            if tok:
                return tok
    except OSError:
        pass
    # 没找到令牌：直接问用户要，粘贴地址或 token 都行，验证通过才保存使用
    print("第一次使用需要 lightapi 的令牌。")
    print("获取方法：浏览器登录面板后打开 https://app.shoc4.zin7.de/web/lightapi/ ，")
    print("把地址栏的地址整个粘贴过来就行（带 ?token= 的那串），也可以只贴 token 本身。")
    while True:
        raw = _ask("请输入 lightapi 地址或令牌：")
        if raw is None or not raw.strip():
            print("未输入令牌，已取消。")
            return ""
        tok = _extract_token(raw)
        if not tok:
            print("没取到令牌，请重新输入。")
            continue
        print("正在验证令牌…")
        if _validate_token(tok):
            print("令牌有效，已保存，以后不用再输。")
            _save_token(tok)
            return tok
        print("令牌无效（请求失败或已过期），请重新获取后粘贴。")


def _need_token():
    # _token() 里已经把原因说清楚了，这里只返回失败码，不重复打印。
    return 1


def _api(method, path, params=None, body=None, tok=None, quiet=False):
    """tok 已给就直接用（后台线程传进来，避免子线程里弹输入提示）；
    quiet=True 时不打印请求失败（后台预取失败不打扰正在输入的用户）。"""
    if tok is None:
        tok = _token()
    if not tok:
        return None, _need_token()
    qs = dict(params or {})
    qs["token"] = tok
    url = BASE_URL + path
    if qs:
        url += "?" + urllib.parse.urlencode(qs)
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
            return (json.loads(raw) if raw.strip() else {}), 0
    except Exception as e:
        # 4xx 是请求本身的问题（如 413 载荷过大），换线路也一样，不重试以免掩盖真因；
        # 网络错误/5xx 才换另一条线路（shoc4 直连 / debi 转发）再试一次
        if isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500:
            if not quiet:
                detail = e.read().decode("utf-8", errors="ignore")[:300]
                print("请求失败：HTTP %s %s" % (e.code, detail))
            return None, 1
        other = BASE_URLS[1] if BASE_URL == BASE_URLS[0] else BASE_URLS[0]
        try:
            url2 = other + path + (("?" + urllib.parse.urlencode(qs)) if qs else "")
            req2 = urllib.request.Request(url2, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req2, timeout=60) as resp:
                globals()["BASE_URL"] = other
                raw = resp.read().decode("utf-8")
                return (json.loads(raw) if raw.strip() else {}), 0
        except Exception:
            pass
        if isinstance(e, urllib.error.HTTPError):
            detail = e.read().decode("utf-8", errors="ignore")[:300]
            if not quiet:
                print("请求失败：HTTP %s %s" % (e.code, detail))
        elif not quiet:
            print("请求失败：%s" % e)
        return None, 1


def _esc_filter_value(v):
    return v.replace("\\", "\\\\").replace('"', '\\"')


def _get_project(name):
    # fields 只取摘要：hashes 全量字段数万条时 >10MB，整条拉取会被判
    # upstream response too large (502)。重复比对改服务端 check_hashes 分批。
    data, rc = _api("GET", "/records/hash_projects",
                    {"filter": 'name="%s"' % _esc_filter_value(name), "perPage": 1,
                     "fields": "id,name,file_count,total_size,updated_at"})
    if data is None:
        return None, rc
    items = data.get("items") or []
    return (items[0] if items else None), 0


def _fetch_projects_bg(tok, holder):
    """后台预取项目列表：只在子线程里跑网络请求，失败也不打印（不打扰主线程正在输入的用户）。
    线路选择（shoc 直连 / debi 转发谁快连谁）也在这里完成，主线程输入不受影响。"""
    try:
        _pick_fastest_base(tok)
        data, rc = _api("GET", "/records/hash_projects",
                        {"perPage": 200, "sort": "name",
                         "fields": "id,name,file_count,total_size,updated_at"},
                        tok=tok, quiet=True)
    except Exception:
        data, rc = None, 1
    holder["data"] = data
    holder["rc"] = rc
    holder["done"].set()


def _pick_project(cfg, prefetch=None):
    """列出已有项目，按序号选用，或输入新项目名。上次用过的项目直接按 Enter 选用。返回项目名，取消返回 None。
    prefetch 是后台预取的结果（步骤 1/2 输路径时就开始取了），到了这一步一般已经取好，不用再等网络。"""
    if prefetch is not None:
        if not prefetch["done"].is_set():
            print("正在加载项目列表…")
        # 等待有界：网络慢时不无限期卡住输入阶段，超时就走手动输入
        prefetch["done"].wait(timeout=20)
        if not prefetch["done"].is_set():
            print("项目列表加载超时（网络慢），可直接输入项目名继续。")
            data, rc = None, 1
        else:
            data, rc = prefetch["data"], prefetch["rc"]
            if data is None:
                # 后台没取到，主线程再试一次（这次带提示）
                data, rc = _api("GET", "/records/hash_projects",
                                {"perPage": 200, "sort": "name",
                                 "fields": "id,name,file_count,total_size,updated_at"})
    else:
        data, rc = _api("GET", "/records/hash_projects",
                        {"perPage": 200, "sort": "name",
                         "fields": "id,name,file_count,total_size,updated_at"})
    if data is None:
        # 列表取不到不等于不能继续：手动输入项目名（已有项目同名即对照该库）
        name = _ask("输入项目名（已有项目同名即对照该库，直接回车取消）：")
        return name or None
    print("（线路：%s）" % ("shoc4 直连" if BASE_URL == BASE_URLS[0] else "debi 转发"))
    items = data.get("items") or []
    last = (cfg or {}).get("last_project") or ""
    if items:
        print("已有项目：")
        for i, it in enumerate(items, 1):
            mark = "（上次用的）" if last and it.get("name") == last else ""
            print("  %d. %s（%s 个文件）%s" % (i, it.get("name", ""), it.get("file_count", 0), mark))
    else:
        print("还没有项目，输入项目名新建。")
    hint = (" [直接按 Enter 用“%s”]" % last) if last else ""
    s = _ask("输入序号选用，或直接输入项目名（不存在则新建）%s：" % hint, last if last else None)
    if s is None or not s:
        return None
    if s.isdigit():
        idx = int(s)
        if 1 <= idx <= len(items):
            return items[idx - 1].get("name")
        print("序号超出范围。")
        return None
    return s


def _create_project(name):
    data, rc = _api("POST", "/records/hash_projects",
                    body={"name": name, "hashes": "[]", "file_count": 0,
                          "total_size": 0, "updated_at": ""})
    if data is None:
        return None, rc
    return data, 0


def _parse_hashes(record):
    raw = record.get("hashes") or "[]"
    try:
        items = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    out = {}
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict) and it.get("hash"):
                out[it["hash"]] = it
    return out



# ---------- 离线模式：本地数据集 ----------
# 网页可下载项目数据集（hashscan-<项目>.json）；把数据集和脚本放同一目录，
# 脚本自动进入离线模式：不连网、不需要令牌，对照数据集找重复，
# 新增 hash 写成 hashscan-<项目>-new-<时间>.json，用户再到网页上传添加。

def _dataset_dirs():
    dirs = []
    try:
        dirs.append(os.path.dirname(os.path.abspath(__file__)))
    except NameError:
        pass
    cwd = os.getcwd()
    if cwd not in dirs:
        dirs.append(cwd)
    return dirs


def _find_datasets():
    found = []
    seen = set()
    for d in _dataset_dirs():
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for name in names:
            if not (name.startswith("hashscan-") and name.endswith(".json")):
                continue
            if "-new-" in name:
                continue
            path = os.path.join(d, name)
            if path in seen:
                continue
            seen.add(path)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue
            if isinstance(data, dict) and data.get("format") == "hashscan-dataset" \
                    and data.get("project") and isinstance(data.get("entries"), list):
                found.append((path, data))
    return found


def _dataset_stored(data):
    out = {}
    for it in data.get("entries") or []:
        if isinstance(it, dict) and it.get("hash"):
            out[it["hash"]] = it
    return out


def _write_new_entries(project, new_entries):
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in project)
    out_dir = _dataset_dirs()[0]
    path = os.path.join(out_dir, "hashscan-%s-new-%s.json" % (safe, ts))
    payload = {
        "format": "hashscan-new",
        "version": 1,
        "project": project,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "entries": new_entries,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    return path


def _fmt_size(n):
    n = int(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%d %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%d B" % n


def _sha256_head(path, head_bytes):
    """只读文件开头 head_bytes 字节算 SHA-256（小于该大小的文件取全部）。"""
    h = hashlib.sha256()
    remaining = head_bytes
    with open(path, "rb") as f:
        while remaining > 0:
            chunk = f.read(min(CHUNK, remaining))
            if not chunk:
                break
            h.update(chunk)
            remaining -= len(chunk)
    return h.hexdigest()


def _sha256_stream(f, head_bytes):
    h = hashlib.sha256()
    remaining = head_bytes
    while remaining > 0:
        chunk = f.read(min(CHUNK, remaining))
        if not chunk:
            break
        h.update(chunk)
        remaining -= len(chunk)
    return h.hexdigest()

_zip_handle = (None, None)


def _sha256_zip_member(item, head_bytes):
    """流式读 zip 成员开头 head_bytes 算 hash，不解压落盘。
    嵌套成员先在内存里逐层打开外层 zip（chain 为嵌套包成员名序列）。"""
    if not item["chain"]:
        # 同一 zip 的成员连续扫描：复用已打开的 ZipFile，避免每成员重读中央目录
        # （数万成员时逐个重开是 O(n^2)）。
        global _zip_handle
        key = item["zip_path"]
        if _zip_handle[0] != key:
            if _zip_handle[1] is not None:
                _zip_handle[1].close()
            _zip_handle = (key, zipfile.ZipFile(key))
        with _zip_handle[1].open(item["member"]) as f:
            return _sha256_stream(f, head_bytes)
    data = None
    for name in item["chain"]:
        zf = zipfile.ZipFile(io.BytesIO(data) if data is not None else item["zip_path"])
        with zf:
            data = zf.read(name)
    zf = zipfile.ZipFile(io.BytesIO(data) if data is not None else item["zip_path"])
    with zf:
        with zf.open(item["member"]) as f:
            return _sha256_stream(f, head_bytes)

def _ask(prompt, default=None):
    """input() 问一句；空输入用 default；EOF/Ctrl-C 返回 None（表示取消）。"""
    try:
        s = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if not s:
        return default
    return s




def _move_unique(src, dest_dir):
    """把 src 移进 dest_dir；同名文件加 (1)(2)... 后缀，绝不覆盖。返回目标路径。"""
    os.makedirs(dest_dir, exist_ok=True)
    base = os.path.basename(src)
    dest = os.path.join(dest_dir, base)
    if not os.path.exists(dest):
        shutil.move(src, dest)
        return dest
    stem, ext = os.path.splitext(base)
    n = 1
    while True:
        cand = os.path.join(dest_dir, "%s (%d)%s" % (stem, n, ext))
        if not os.path.exists(cand):
            shutil.move(src, cand)
            return cand
        n += 1


def _check_existing(proj_id, hashes):
    """服务端比对：分批发送本次 hash，只回已入库的（带库里路径）。
    不再全量拉取已有 hash 列表，库多大响应都不超限。
    返回 (existing_dict, summary_dict, rc)。"""
    existing = {}
    summary = {}
    batches = [hashes[i:i + 2000] for i in range(0, len(hashes), 2000)] or [[]]
    for i, batch in enumerate(batches, 1):
        resp, rc = None, 1
        for attempt in range(1, 11):
            resp, rc = _api("PATCH", "/records/hash_projects/" + proj_id,
                            body={"check_hashes": batch})
            if rc == 0 and isinstance(resp, dict):
                break
            if attempt < 10:
                _wait = min(2 * attempt, 20)
                print("服务端比对第 %d/%d 批失败，%d 秒后自动重试（第 %d 次）…"
                      % (i, len(batches), _wait, attempt))
                time.sleep(_wait)
        if rc != 0 or not isinstance(resp, dict):
            return None, None, 1
        existing.update(resp.get("existing") or {})
        summary = resp
        if len(batches) > 1:
            print("服务端比对进度：第 %d/%d 批（已确认与库重复 %d 个）"
                  % (i, len(batches), len(existing)))
    return existing, summary, 0


def _upload_new_entries(proj_id, new_entries, state=None, state_key="new"):
    """分批上传新增 hash：每批至多 2000 条且载荷约 2MB 以内（服务端单请求
    上限 10MB，整批 35576 条曾超限 413 并被面板掩盖成 502）。
    每批失败自动重试最多 30 次（退避 2s→30s，约 11 分钟），不用等用户
    按 Enter 才继续；每批成功后把进度写进断点续传状态，进程被杀/退出后
    重跑直接续传剩余批次，不再重新扫描。state 里 sent_<key> 是之前已传
    条数（按同一清单顺序）。返回 (rc, 最后响应, 本轮新传条数)。"""
    batches = []
    cur, cur_bytes = [], 0
    for e in new_entries:
        n = len(json.dumps(e, ensure_ascii=False).encode("utf-8")) + 1
        if cur and (len(cur) >= 2000 or cur_bytes + n > 2 * 1024 * 1024):
            batches.append(cur); cur, cur_bytes = [], 0
        cur.append(e); cur_bytes += n
    if cur:
        batches.append(cur)
    base = int((state or {}).get("sent_" + state_key) or 0) if state else 0
    offset = 0
    done = 0
    resp = None
    for i, batch in enumerate(batches, 1):
        if offset + len(batch) <= base:
            offset += len(batch)
            continue
        ok = False
        for attempt in range(1, 31):
            resp, rc = _api("PATCH", "/records/hash_projects/" + proj_id,
                            body={"add_hashes": batch,
                                  "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
            if rc == 0:
                ok = True
                break
            wait = min(2 * attempt, 30)
            print("上传第 %d/%d 批失败，%d 秒后自动重试（第 %d/30 次，不用等你按 Enter）…"
                  % (i, len(batches), wait, attempt))
            time.sleep(wait)
        if not ok:
            print("上传中断：第 %d/%d 批失败，已成功 %d/%d 条。续传状态已保存，"
                  "重跑同一目录同一项目将直接续传，不再重新扫描。"
                  % (i, len(batches), base + done, len(new_entries)))
            return 1, resp, done
        offset += len(batch)
        done += len(batch)
        if state is not None:
            state["sent_" + state_key] = base + done
            _save_upload_state(state)
        print("上传进度：第 %d/%d 批完成（累计 %d/%d 条）" % (i, len(batches), base + done, len(new_entries)))
    return 0, resp, done


def _cmd_scan(args):
    cfg = _load_config()
    # --- 解析命令行参数（给了就直接用）---
    root = None
    project = None
    dup_dir = None
    head_mb = None
    positional = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--project" and i + 1 < len(args):
            project = args[i + 1]; i += 2
        elif a == "--dup-dir" and i + 1 < len(args):
            dup_dir = args[i + 1]; i += 2
        elif a == "--head-size" and i + 1 < len(args):
            head_mb = args[i + 1]; i += 2
        elif a.startswith("--"):
            print("未知参数：%s" % a)
            return 1
        else:
            positional.append(a); i += 1
    if positional:
        root = positional[0]

    # --- 离线模式：同目录有数据集就自动离线（不连网、不要令牌）---
    offline_data = None
    if not project:
        datasets = _find_datasets()
        if len(datasets) == 1:
            offline_data = datasets[0][1]
            project = offline_data.get("project")
            print("离线模式：使用同目录数据集 %s（项目 %s，%d 条）。" % (
                os.path.basename(datasets[0][0]), project,
                len(offline_data.get("entries") or [])), flush=True)
        elif len(datasets) > 1:
            print("同目录有多个数据集，选一个（输入序号，直接回车走在线模式）：")
            for i, (path, data) in enumerate(datasets, 1):
                print("  %d. %s（项目 %s，%d 条）" % (
                    i, os.path.basename(path), data.get("project"),
                    len(data.get("entries") or [])))
            choice = _ask("选数据集序号：")
            if choice and choice.strip().isdigit():
                idx = int(choice.strip()) - 1
                if 0 <= idx < len(datasets):
                    offline_data = datasets[idx][1]
                    project = offline_data.get("project")

    # --- 项目列表后台预取：令牌先在主线程解析好（首次运行会问一次），
    # 再起子线程取项目列表；用户输路径、答配置问题的时间里，列表已经在后台取，
    # 到步骤 2/2 一般直接就能选，不用在输入完路径后干等网络。命令行已给 --project 的不用预取。---
    prefetch = None
    if offline_data is None and not project:
        tok = _token()
        if not tok:
            return _need_token()
        # 线路选择放进后台预取线程：输入阶段不被网络阻塞（双击脚本铁律）
        prefetch = {"done": threading.Event(), "data": None, "rc": 1}
        threading.Thread(target=_fetch_projects_bg, args=(tok, prefetch), daemon=True).start()

    # --- 头部大小：只在首次运行时问一次，存进配置文件；以后直接用 ---
    if head_mb is None:
        head_mb = _ensure_head_mb(cfg)
        if head_mb is None:
            return 1
    else:
        try:
            head_mb = float(head_mb)
            if head_mb <= 0:
                raise ValueError
        except (ValueError, TypeError):
            print("头部大小无效，用默认 1 MB。")
            head_mb = DEFAULT_HEAD_MB

    # --- 步骤 1/2：输入一个路径 ---
    if not root:
        while True:
            root = _ask("步骤 1/2：扫描哪个目录（例如 D:\\照片）：")
            if root is None:
                print("已取消。")
                return 1
            if not root:
                print("未输入目录，已取消。")
                return 1
            if os.path.isdir(root) or (os.path.isfile(root) and _is_zip(root)):
                break
            print("目录不存在：%s，请重新输入。" % root)
            root = None
    elif not (os.path.isdir(root) or (os.path.isfile(root) and _is_zip(root))):
        print("目录不存在：%s" % root)
        return 1
    root = os.path.abspath(root)

    # --- 步骤 2/2：选项目 ---
    if not project:
        print("步骤 2/2：选项目（对照哪个库）")
        project = _pick_project(cfg, prefetch=prefetch)
        if not project:
            print("未选择项目，已取消。")
            return 1

    if not dup_dir:
        # 默认：重复文件放目标文件夹的子文件夹，不再追问（可用 --dup-dir 改）
        dup_dir = os.path.join(root if os.path.isdir(root) else os.path.dirname(root), "duplicates")
        print("重复文件默认移到目标文件夹的子文件夹：%s" % dup_dir)
    head_bytes = int(head_mb * 1024 * 1024)
    if head_bytes < 1024:
        head_bytes = 1024
    dup_abs = os.path.abspath(dup_dir) if dup_dir else None

    if offline_data is not None:
        proj = None
        stored = _dataset_stored(offline_data)
    else:
        proj, rc = _get_project(project)
        if proj is None and rc != 0:
            return rc
        if proj is None:
            print("项目 %s 不存在，新建空项目。" % project)
            proj, rc = _create_project(project)
            if proj is None:
                return rc
        stored = {}
        # 头部大小统计走服务端比对接口的摘要，不拉全量 hashes
        _ex, _summary, _rc = _check_existing(proj["id"], [])
        if _rc != 0:
            return _rc
        proj_summary = _summary or {}
        # 断点续传：上次上传中断留下的状态（同项目同根目录）直接续传剩余
        # 批次，不再重新扫描/比对。
        _ust = _load_upload_state()
        if _ust and _ust.get("proj_id") == proj["id"] and \
                os.path.abspath(_ust.get("root") or "") == root:
            _rem_rep = (_ust.get("repath_entries") or [])[int(_ust.get("sent_repath") or 0):]
            _rem_new = (_ust.get("new_entries") or [])[int(_ust.get("sent_new") or 0):]
            if _rem_rep or _rem_new:
                print("发现未完成的上传：%d 条路径更新、%d 条新增待续传，跳过重新扫描，直接续传…"
                      % (len(_rem_rep), len(_rem_new)))
                if _rem_rep:
                    _rrc, _, _ = _upload_new_entries(proj["id"], _ust.get("repath_entries") or [],
                                                       state=_ust, state_key="repath")
                    if _rrc != 0:
                        return _rrc
                if _rem_new:
                    _rrc, _rresp, _ = _upload_new_entries(proj["id"], _ust.get("new_entries") or [],
                                                           state=_ust, state_key="new")
                    if _rrc != 0:
                        return _rrc
                _clear_upload_state()
                print("续传完成：项目 %s 已补齐。" % project)
                return 0
            _clear_upload_state()

    # 头部大小一致性提醒：不同头部大小算出的 hash 不可比
    if offline_data is not None:
        stored_heads = set()
        no_head = 0
        for e in stored.values():
            if e.get("head_mb") is None:
                no_head += 1
            else:
                stored_heads.add(e.get("head_mb"))
    else:
        stored_heads = set()
        for k in (proj_summary.get("head_mb_counts") or {}):
            try:
                stored_heads.add(float(k) if "." in k else int(k))
            except ValueError:
                pass
        no_head = int(proj_summary.get("no_head") or 0)
    if no_head:
        print("注意：项目里有 %d 条未记录头部大小的旧记录，无法确认是否可比。" % no_head)
    if stored_heads and head_mb not in stored_heads:
        print("注意：项目里已有用 %s MB 头部扫描的记录，本次用 %s MB，两者 hash 不可比，"
              "同一文件可能被当成两个。建议以后固定用一个头部大小。" % (
                  sorted(stored_heads), head_mb))

    files, zip_errors = _collect_files(root, dup_abs)
    total = len(files)
    zip_members = sum(1 for it in files if it["kind"] == "zip")
    print("共 %d 个文件（其中 zip 内成员 %d 个），开始扫描…" % (total, zip_members))
    for disp, err in zip_errors:
        print("跳过（zip）：%s（%s）" % (disp, err))
    cache = _load_cache()
    cache_norm = {_norm_path(k): v for k, v in cache.items()}
    cache_hits = 0
    cache_dirty = False
    scanned = 0
    dups_lib = []
    dups_self = []
    added = 0
    already_seen = 0  # 同路径重扫 / 已搬移：已入库，不算重复
    repath = []  # 搬移后待更新库里路径的记录
    roots_by_project = _scan_roots(cfg)
    old_roots = list(roots_by_project.get(project) or [])
    canon_root = _canon_root(root)
    if canon_root in old_roots:
        print("该文件夹之前已在项目 %s 中索引过，本次为增量复核：已入库的文件不再报重复。" % project)
    else:
        for other_proj, other_roots in roots_by_project.items():
            if other_proj != project and canon_root in (other_roots or []):
                print("注意：该文件夹之前已在项目 %s 中索引过，现在对照项目 %s；"
                      "同一内容在不同项目里会各存一份。" % (other_proj, project))
                break
    skipped = len(zip_errors)
    merged = dict(stored)
    batch_first = {}  # 本批里每个 hash 首次出现的本地路径（归一后比较用）
    firsts = []  # 本批首次出现的条目（在线模式扫完后送服务端比对）
    last_pct = -1
    ckpt_at = time.time()
    ckpt_count = 0
    try:
        for item in files:
            fpath = item["path"]
            stat_path = item.get("zip_path") or fpath
            try:
                st = os.stat(stat_path)
            except OSError as e:
                print("跳过（读不到）：%s (%s)" % (fpath, e))
                skipped += 1; scanned += 1; continue
            size = item["size"] if item["kind"] == "zip" else st.st_size
            cent = cache.get(fpath)
            cache_ok = (isinstance(cent, dict) and cent.get("hash")
                    and int(cent.get("size") or -1) == size
                    and int(cent.get("mtime") or -1) == int(st.st_mtime)
                    and float(cent.get("head_mb") or -1) == head_mb)
            if item["kind"] == "zip":
                cache_ok = cache_ok and int(cent.get("crc") or -1) == item["crc"] \
                    and int(cent.get("zip_size") or -1) == st.st_size
            if cache_ok:
                digest = cent["hash"]; cache_hits += 1
            else:
                try:
                    if item["kind"] == "zip":
                        digest = _sha256_zip_member(item, head_bytes)
                    else:
                        digest = _sha256_head(fpath, head_bytes)
                except Exception as e:
                    print("跳过（读不到，加密/损坏成员）：%s (%s)" % (fpath, e))
                    skipped += 1; scanned += 1; continue
                cent = {"hash": digest, "size": size, "mtime": int(st.st_mtime),
                        "head_mb": head_mb}
                if item["kind"] == "zip":
                    cent["crc"] = item["crc"]; cent["zip_size"] = st.st_size
                cache[fpath] = cent
                cache_dirty = True
                ckpt_count += 1
            scanned += 1
            if digest in batch_first:
                # 本批里已出现过：路径相同是同一文件出现两次，不算重复；
                # 路径不同是本批内真重复。
                if _norm_path(fpath) == _norm_path(batch_first[digest]):
                    already_seen += 1
                else:
                    dups_self.append((digest, fpath, batch_first[digest],
                                      item["kind"]))
            elif digest in merged:
                first_path = merged[digest].get("path", "")
                if _norm_path(fpath) == _norm_path(first_path):
                    # 与库里路径相同：同一文件重扫，已入库，不算重复
                    already_seen += 1
                elif digest in stored and _is_relocated(
                        fpath, root, item["kind"], item.get("zip_path"),
                        item.get("member"), first_path, old_roots,
                        digest=digest, cache_norm=cache_norm):
                    # 离线模式：库里那条就是本文件搬家前的记录
                    already_seen += 1
                    repath.append({"hash": digest, "path": fpath,
                                   "size": size, "mtime": int(st.st_mtime),
                                   "head_mb": head_mb, "update_path": True})
                else:
                    entry = (digest, fpath, first_path, item["kind"])
                    (dups_lib if digest in stored else dups_self).append(entry)
                batch_first[digest] = fpath
            else:
                merged[digest] = {"hash": digest, "path": fpath, "size": size,
                                  "mtime": int(st.st_mtime), "head_mb": head_mb,
                                  "_kind": item["kind"],
                                  "_zip_path": item.get("zip_path"),
                                  "_member": item.get("member")}
                firsts.append(merged[digest])
                batch_first[digest] = fpath
                added += 1
            if total:
                pct = scanned * 100 // total
                if pct != last_pct:
                    _show_progress(scanned, total); last_pct = pct
            # checkpoint：每 30 秒或每 200 个新算文件原子落盘，中断后重跑续跑
            if cache_dirty and (ckpt_count >= 200 or time.time() - ckpt_at >= 30):
                if _save_cache(cache):
                    cache_dirty = False
                ckpt_at = time.time(); ckpt_count = 0
    except KeyboardInterrupt:
        if cache_dirty:
            _save_cache(cache)
        print("\n已中断：已算 hash 已保存到本地缓存，重跑将自动续跑跳过已处理文件。")
        return 1
    print()

    # 扫描结果先落本地缓存再上传：上传失败（413/502）时，下次重跑直接复用缓存，
    # 不用把 2763 个文件重新读一遍算 hash。
    # 无论是否新算，上传前都把缓存落盘确认一次：上传失败后重跑只读缓存、
    # 只续传，不重新计算 hash（35576 个 zip 成员重算代价太大）。
    if _save_cache(cache):
        print("本地缓存已落盘：%d 条（%s），上传失败重跑将命中缓存、不重算。" % (len(cache), CACHE_FILE))
    else:
        print("警告：本地缓存落盘失败（%s），上传失败后重跑可能要重新计算。" % CACHE_FILE)
    if cache_hits:
        print("本地缓存命中 %d 个文件（未改动，直接复用上次的 hash，未重新读文件）。" % cache_hits)

    # 增量上传：只发本次新增的条目（add_hashes），服务端合并进库。
    # 以前是全量清单 PATCH，清单随库变大，迟早超服务端上限（2MB 时 413/502）。
    # 现在单次上传只有新增的几条，库多大都不怕；服务端返回更新后的总数。
    if offline_data is not None:
        new_entries = [v for k, v in merged.items() if k not in stored]
        merged_count = len(merged)
        merged_total = sum(int(v.get("size") or 0) for v in merged.values())
    else:
        existing, summary, rc = _check_existing(
            proj["id"], [e["hash"] for e in firsts])
        if rc != 0:
            print("服务端比对失败，扫描结果已在本地缓存，重跑将命中缓存只重试比对/上传。")
            return rc
        # 去重以 hash 为准、路径只作定位：同路径重扫与搬移都不算重复
        new_entries, lib_dups, lib_already, repath_lib = _classify_vs_library(
            firsts, existing, root, old_roots, cache_norm=cache_norm)
        dups_lib.extend(lib_dups)
        already_seen += lib_already
        repath.extend(repath_lib)
        added = len(new_entries)
        merged_count = int(summary.get("file_count") or 0) + added
        merged_total = int(summary.get("total_size") or 0) + sum(
            int(v.get("size") or 0) for v in new_entries)
    for e in new_entries:
        e.pop("_kind", None)
        e.pop("_zip_path", None)
        e.pop("_member", None)
    # 搬移的文件：只更新库里的路径，不算新增、不算重复
    # 上传前先把待传清单落盘为断点续传状态：失败自动重试，实在中断重跑直接续传。
    _ustate = None
    if offline_data is None and (repath or new_entries):
        _ustate = {"project": project, "proj_id": proj["id"], "root": root,
                   "new_entries": new_entries, "repath_entries": repath,
                   "sent_new": 0, "sent_repath": 0}
        _save_upload_state(_ustate)
    if repath and offline_data is None:
        print("已搬移 %d 个文件（旧路径已不存在，只更新库里的路径，不算重复）…" % len(repath))
        rc, _resp, _sent = _upload_new_entries(proj["id"], repath,
                                                state=_ustate, state_key="repath")
        if rc != 0:
            print("警告：路径更新上传失败，续传状态已保存，重跑将直接续传，不影响本次去重结果。")
    if offline_data is not None:
        if new_entries:
            out_path = _write_new_entries(project, new_entries)
            print("离线模式：%d 条新 hash 已写入 %s" % (len(new_entries), out_path))
            print("到网页 https://app.shoc4.zin7.de/site/hashscan/ 上传这个文件即可添加进项目。")
        else:
            print("离线模式：没有新 hash，不生成文件。")
    elif new_entries:
        print("新增 %d 条，分批上传中…" % len(new_entries))
        rc, resp, _sent = _upload_new_entries(proj["id"], new_entries,
                                               state=_ustate, state_key="new")
        if rc != 0:
            print("扫描结果已在本地缓存（%s），不要删除 cache.json；"
                  "续传状态已保存，重跑同一目录同一项目将直接续传剩余批次，不再重新扫描。" % CACHE_FILE)
            return rc
        _clear_upload_state()
        if isinstance(resp, dict):
            if resp.get("file_count") is not None:
                merged_count = int(resp["file_count"])
            if resp.get("total_size") is not None:
                merged_total = int(resp["total_size"])

    dups = dups_lib + dups_self
    print("扫描完成：%s（头部 %s MB）" % (root, head_mb))
    print("  本次扫描：%d 个文件，新增 %d 个，与库重复 %d 个，本批内重复 %d 个，"
          "已入库 %d 个（同路径重扫/已搬移，不算重复）%s" % (
        scanned, added, len(dups_lib), len(dups_self), already_seen,
        ("，跳过 %d 个" % skipped) if skipped else ""))
    if repath and offline_data is not None:
        print("  其中 %d 个是搬移文件：离线模式下路径更新不进 -new- 文件，"
              "下次重新下载数据集后才刷新。" % len(repath))
    print("  项目 %s 现有：%d 个文件，共 %s" % (
        project, merged_count, _fmt_size(merged_total)))
    if dups_lib:
        print("与库重复的文件：")
        for digest, local, stored_path, _k in dups_lib[:50]:
            print("  %s" % digest)
            print("    本地：%s" % local)
            print("    库里已有：%s" % stored_path)
    if dups_self:
        print("本批内重复的文件（只保留第一个，其余的视为重复）：")
        for digest, local, first_path, _k in dups_self[:50]:
            print("  %s" % digest)
            print("    本地：%s" % local)
            print("    本批首次出现：%s" % first_path)

    if len(dups_lib) > 50 or len(dups_self) > 50:
        print("（重复清单只列前 50 条，共 %d 条）" % len(dups))
    movable = [d for d in dups if d[3] == "file"]
    zip_dups = [d for d in dups if d[3] == "zip"]
    if zip_dups:
        print("其中 %d 个是 zip 内重复成员，只报告、不移动（成员不能单独移出 zip）。" % len(zip_dups))
    if movable:
        print()
        confirm = _ask("移动以上 %d 个重复文件到 %s？直接回车移动，输入 n 取消：" % (
            len(movable), dup_abs), default="y")
        # 默认回车即移动：记录已添加，不移走的话下次扫描会全部再次报重复、没法二次筛选
        if confirm is None or confirm.strip().lower() in ("n", "no"):
            print("已取消移动（hash 已记录，文件没动）。")
            return 0
        moved = 0
        failed = 0
        for digest, local, stored_path, _k in movable:
            if not os.path.exists(local):
                print("跳过（已不在）：%s" % local)
                continue
            try:
                dest = _move_unique(local, dup_abs)
                print("已移动：%s -> %s" % (local, dest))
                moved += 1
            except OSError as e:
                print("移动失败：%s (%s)" % (local, e))
                failed += 1
        print("移动完成：%d 个已移入 %s，失败 %d 个。" % (moved, dup_abs, failed))
    _record_scan_root(cfg, project, root)
    cfg["last_project"] = project
    _save_config(cfg)
    return 0


def _cmd_delete(args):
    name = args[0] if args else None
    if not name:
        name = _pick_project(_load_config())
        if not name:
            print("未选择项目，已取消。")
            return 1
    proj, rc = _get_project(name)
    if proj is None and rc != 0:
        return rc
    if proj is None:
        print("没有这个项目：%s" % name)
        return 1
    n = proj.get("file_count", 0)
    print("删除项目 %s 会删掉该项目下全部 %s 条 hash 记录，此操作不可恢复。" % (name, n))
    confirm = _ask("输入项目名确认删除（输入其他内容取消）：")
    if confirm != name:
        print("已取消删除。")
        return 0
    _, rc = _api("DELETE", "/records/hash_projects/" + proj["id"])
    if rc != 0:
        return rc
    print("已删除项目 %s。" % name)
    return 0


def _cmd_list():
    tok = _token()
    if tok:
        _pick_fastest_base(tok)
    data, rc = _api("GET", "/records/hash_projects",
                    {"perPage": 200, "sort": "name",
                     "fields": "id,name,file_count,total_size,updated_at"})
    if data is None:
        return rc
    items = data.get("items") or []
    if not items:
        print("还没有项目。用 hashscan.py scan <目录> --project <项目名> 创建一个。")
        return 0
    print("%-20s %-10s %-12s %s" % ("项目名", "文件数", "总大小", "更新时间"))
    for it in items:
        print("%-20s %-10s %-12s %s" % (
            it.get("name", ""), it.get("file_count", 0),
            _fmt_size(it.get("total_size", 0)), it.get("updated_at") or "-"))
    return 0


def _cmd_stats(args):
    name = args[0] if args else None
    if not name:
        name = _pick_project(_load_config())
        if not name:
            print("未选择项目，已取消。")
            return 1
    proj, rc = _get_project(name)
    if proj is None and rc != 0:
        return rc
    if proj is None:
        print("没有这个项目：%s" % name)
        return 1
    _ex, summary, rc = _check_existing(proj["id"], [])
    if rc != 0:
        return rc
    total = int(summary.get("total_size") or 0)
    heads = sorted((summary.get("head_mb_counts") or {}).keys())
    print("项目：%s" % name)
    print("  文件数：%d" % int(summary.get("file_count") or 0))
    print("  总大小：%s" % _fmt_size(total))
    print("  头部大小：%s MB" % (", ".join(str(h) for h in heads) if heads else "未知"))
    print("  更新：%s" % (proj.get("updated_at") or "-"))
    return 0




def main(argv):
    print("hashscan 启动中…", flush=True)
    args = argv[1:]
    if not args:
        return _cmd_scan([])
    if args[0] in ("-h", "--help", "help"):
        print(__doc__.strip())
        return 0
    cmd = args[0]
    if cmd == "scan":
        return _cmd_scan(args[1:])
    if cmd == "list":
        return _cmd_list()
    if cmd == "stats":
        return _cmd_stats(args[1:])
    if cmd == "delete":
        return _cmd_delete(args[1:])
    print("未知命令：%s（用 hashscan.py --help 看用法）" % cmd)
    return 1


def _pause_before_exit(rc):
    """双击运行时控制台不会一闪而过：结束时停住，等用户按 Enter 再退出。
    正常完成和出错都停住，这样一眼就能分清是正常结束还是闪退。"""
    try:
        if rc == 0:
            input("\n已完成，按 Enter 退出…")
        else:
            input("\n已结束（未完成，原因见上方），按 Enter 退出…")
    except (EOFError, KeyboardInterrupt):
        print()


if __name__ == "__main__":
    _rc = 0
    # 不带参数就是交互式（双击运行也是这种）：结束时停住等用户按 Enter，
    # 否则控制台直接关闭，分不清是正常结束还是出错闪退。带参数的命令行用法不暂停。
    _interactive = len(sys.argv) <= 1
    try:
        _rc = main(sys.argv)
    except KeyboardInterrupt:
        print("\n已取消。")
        _rc = 1
    except Exception:
        import traceback
        traceback.print_exc()
        _rc = 1
    if _interactive:
        _pause_before_exit(_rc)
    sys.exit(_rc)
