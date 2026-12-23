# -*- coding: utf-8 -*-
"""本地代理服务器 - 解决CORS跨域限制 + 指数缓存文件存储 + 通达信联动"""
import http.server
import json
import urllib.request
import urllib.parse
import os
import sys
import subprocess
import ctypes
if sys.platform == 'win32':
    import ctypes.wintypes  # 仅Windows可用；Linux(云服务器/CI)导入会失败，故条件导入
import time
import threading

PORT = 8002
DIRECTORY = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(DIRECTORY, 'cache')

# 云端数据同步：填你的 GitHub 仓库 raw 前缀(公开仓库)，启动时拉取云端归档数据补齐本地历史。
# 例: 'https://raw.githubusercontent.com/你的用户名/仓库名/main'；留空则不同步。
GITHUB_RAW_BASE = 'https://raw.githubusercontent.com/sl860117918-spec/shichangdongxiang/main'
# raw 源在国内经常超时，备用 jsDelivr 镜像(同仓库同分支)；只用于补齐历史，损坏不了本地新数据。
GITHUB_CDN_BASE = 'https://cdn.jsdelivr.net/gh/sl860117918-spec/shichangdongxiang@main'


def _fetch_remote_json(fname, timeout=20, attempts=2):
    """依次尝试 raw 主源 → jsDelivr 镜像，各重试 attempts 次。全部失败抛最后一个异常。"""
    urls = [f'{GITHUB_RAW_BASE}/cache/{fname}']
    if GITHUB_CDN_BASE:
        urls.append(f'{GITHUB_CDN_BASE}/cache/{fname}')
    last = None
    for url in urls:
        for _ in range(attempts):
            try:
                with urllib.request.urlopen(url, timeout=timeout) as resp:
                    return json.loads(resp.read().decode('utf-8'))
            except Exception as e:
                last = e
    raise last


def sync_cache_from_github():
    """启动时从 GitHub 拉取归档数据(fupan/boom)合并到本地，补齐缺失的历史日期。
    同名日期以本地为准(本地盘中持续更新)。返回 True 表示全部文件同步成功。"""
    if not GITHUB_RAW_BASE:
        return True
    all_ok = True
    for fname in ('fupan_plates.json', 'boom_reasons.json'):
        try:
            remote = _fetch_remote_json(fname)
            if not isinstance(remote, dict):
                all_ok = False
                continue
            local_path = os.path.join(CACHE_DIR, fname)
            local = {}
            if os.path.exists(local_path):
                try:
                    with open(local_path, 'r', encoding='utf-8') as f:
                        local = json.load(f)
                except Exception:
                    local = {}
            merged = dict(remote)
            if isinstance(local, dict):
                merged.update(local)  # 本地覆盖同名日期，远端补齐缺失历史
            ensure_cache_dir()
            with open(local_path, 'w', encoding='utf-8') as f:
                json.dump(merged, f, ensure_ascii=False)
            filled = sorted(set(remote) - set(local))
            print(f'[云端同步] {fname} 已合并(云端{len(remote)}项, 本次补齐{len(filled)}个日期)')
        except Exception as e:
            all_ok = False
            print(f'[云端同步] {fname} 失败: {e}')
    return all_ok


def _sync_retry_worker(max_rounds=12, interval=300):
    """后台重试：启动同步失败后每 5 分钟重试一次，最多 12 次(约 1 小时)，成功即停。
    本地缓存始终可用，重试只影响历史日期补齐，不阻塞服务启动。"""
    for i in range(max_rounds):
        time.sleep(interval)
        print(f'[云端同步] 后台重试第 {i + 1}/{max_rounds} 次...')
        if sync_cache_from_github():
            print('[云端同步] 重试成功，缺失的历史日期已补齐')
            return
    print('[云端同步] 重试结束仍未成功；本地缓存不受影响，可稍后重启再试')

# ========== 通达信联动 ==========
TDX_PATH = None
user32 = ctypes.windll.user32 if sys.platform == 'win32' else None  # 仅Windows有windll，云端采集(Linux)需可导入

PROXY_ROUTES = {
    '/api/market_movement': 'https://baoer-api.xuangubao.com.cn/baoer_backend/api/messages/todayDaPanYiDong',
    '/api/plate_data': 'https://api-ddc-wscn.xuangubao.com.cn/plate/data',
    '/api/theme_news': 'https://emcfgdata.securities.eastmoney.com/exterApi/indexTab/getThemeNewsData',
    '/api/limit_down': 'https://flash-api.xuangubao.cn/api/pool/detail?pool_name=limit_down',
    '/api/limit_up': 'https://flash-api.xuangubao.cn/api/pool/detail?pool_name=limit_up',
}

# 开盘红大盘异动接口 (POST)
KPH_MARKET_URL = 'https://apphwshhq.kaipanhong.com/w1/api/index.php'
KPH_BODY = 'Red=1&a=ZhiBoContent&apiv=w46&c=ConceptionPoint&PhoneOSNew=1&DeviceID=1e696c21-9a56-3484-8966-4dbbc473ec0c&VerSion=6.1.6&index=0&'
KPH_HEADERS = {
    'User-Agent': 'Dalvik/2.1.0 (Linux; U; Android 9; 24129PN74C Build/PQ3A.190605.06171433)',
    'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
}
KPH_MOOD_BODY = 'Red=1&a=MoodNumCount&apiv=w46&c=MarketMood&PhoneOSNew=1&DeviceID=1e696c21-9a56-3484-8966-4dbbc473ec0c&VerSion=6.1.6&'

KPH_CAP_URL = 'https://apphq.longhuvip.com/w1/api/index.php?a=MarketCapacity&apiv=w31&Type=0&c=HomeDingPan'
KPH_CAP_HEADERS = {
    'User-Agent': 'Dalvik/2.1.0 (Linux; U; Android 10)',
    'Accept': 'application/json,*/*',
}

# 开盘红精选板块(实时强度)
KPL_SECTORS_URL = ('https://apphq.longhuvip.com/w1/api/index.php?Order=1&a=RealRankingInfo'
                   '&st=60&c=ZhiShuRanking&Type=1&ZSType=7&Index=0&apiv=w26')
KPL_SECTORS_HEADERS = {
    'User-Agent': 'Dalvik/2.1.0 (Linux; U; Android 14; V2178A Build/UP1A.231005.007)',
}

# 开盘红板块爆发原因
KPL_BOOM_URL = ('https://apphq.longhuvip.com/w1/api/index.php?a=GetBaseFaceListZDEvnArtNew'
                '&c=ZhiShuL2Data&StockID={code}'
                '&PhoneOSNew=1&DeviceID=web-{ts}&VerSion=5.23.0.4&UserID=0&Token=')
KPL_BOOM_HEADERS = {'User-Agent': 'Dalvik/2.1.0'}

# 开盘啦实时涨停(用于盘中按板块统计涨停家数)
KPL_ZT_URL = ('https://apphq.longhuvip.com/w1/api/index.php?Order=0&a=DailyLimitPerformance'
              '&st=2000&c=HomeDingPan&PhoneOSNew=1&DeviceID=web-{dev}&VerSion=5.23.0.4'
              '&Index=0&PidType={pid}&apiv=w39&Type=4&')
_ZT_COUNT_CACHE = {'ts': 0.0, 'data': None}
_ZT_COUNT_LOCK = threading.Lock()

# 开盘啦涨停复盘(GetPlateInfo_w38)：个股[17]字段前缀=所属概念(与APP一致)，仅最新交易日
KPL_FUPAN_URL = ('https://apphq.longhuvip.com/w1/api/index.php?a=GetPlateInfo_w38&st=1000'
                 '&c=DailyLimitResumption&Index=0&apiv=w42&')
FUPAN_CACHE_FILE = os.path.join(CACHE_DIR, 'fupan_plates.json')
_FUPAN_CACHE = {'ts': 0.0, 'data': None}
_FUPAN_LOCK = threading.Lock()


def _load_fupan_archive():
    """读取按日期归档的复盘缓存 {date: {plates,reasons}}。
    兼容旧版单条格式 {plates,reasons,date}，读到时自动迁移为归档结构。"""
    try:
        if os.path.exists(FUPAN_CACHE_FILE):
            with open(FUPAN_CACHE_FILE, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict):
                # 旧版单条：{plates, reasons, date}
                if d.get('plates') is not None and 'date' in d:
                    date = str(d.get('date') or '')
                    if date:
                        return {date: {'plates': d.get('plates') or {}, 'reasons': d.get('reasons') or {}}}
                    return {}
                # 新版归档：{date: {plates,reasons}}
                return {k: v for k, v in d.items() if isinstance(v, dict) and 'plates' in v}
    except Exception as e:
        print(f"[涨停复盘] 读取本地缓存失败: {e}")
    return {}


def _save_fupan_file(data):
    """按日期归档合并写入(不再每天覆盖)，历史日概念/原因可回看。保留最近60天。"""
    try:
        ensure_cache_dir()
        date = str(data.get('date') or '')
        if not date:
            return
        archive = _load_fupan_archive()
        archive[date] = {'plates': data.get('plates') or {}, 'reasons': data.get('reasons') or {}}
        keys = sorted(archive.keys())
        if len(keys) > 60:
            for k in keys[:-60]:
                archive.pop(k, None)
        tmp = FUPAN_CACHE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(archive, f, ensure_ascii=False)
        os.replace(tmp, FUPAN_CACHE_FILE)
    except Exception as e:
        print(f"[涨停复盘] 写入本地缓存失败: {e}")


def get_fupan_by_date(date):
    """按日期取复盘缓存 {plates,reasons,date}。date 支持 YYYYMMDD 或 YYYY-MM-DD。"""
    d = (date or '').strip()
    if len(d) == 8 and d.isdigit():
        d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
    v = _load_fupan_archive().get(d)
    if v:
        return {'plates': v.get('plates') or {}, 'reasons': v.get('reasons') or {}, 'date': d}
    return {'plates': {}, 'reasons': {}, 'date': d}


def fetch_fupan_plate_map():
    """返回 {'plates': {纯代码: [概念名...]}, 'reasons': {纯代码: 原因全文}, 'date': 'YYYY-MM-DD'}。
    个股[17]字段格式：'概念A+概念B；原因解读全文'。分号前按 + 拆分为概念列表，分号后为个股涨停原因。
    仅最新交易日。内存缓存60秒 + 本地文件持久化(重启可用 / API失败时回退)。"""
    now = time.time()
    with _FUPAN_LOCK:
        if _FUPAN_CACHE['data'] is not None and now - _FUPAN_CACHE['ts'] < 60:
            return _FUPAN_CACHE['data']
    out = {}
    reasons = {}
    fupan_date = ''
    try:
        req = urllib.request.Request(KPL_FUPAN_URL, headers=KPL_SECTORS_HEADERS)
        with urllib.request.urlopen(req, timeout=12) as resp:
            d = json.loads(resp.read().decode('utf-8'))
        fupan_date = str(d.get('date') or '')
        for entry in (d.get('list') or []):
            for s in (entry.get('StockList') or []):
                if not isinstance(s, list) or len(s) < 18:
                    continue
                code = str(s[0])
                raw = str(s[17] or '')
                if not code or not raw:
                    continue
                prefix = raw
                reason_text = ''
                for sep in ('；', ';'):
                    if sep in raw:
                        prefix, reason_text = raw.split(sep, 1)
                        break
                names = [n.strip() for n in prefix.split('+') if n.strip()]
                if names:
                    out[code] = names
                reason_text = reason_text.strip()
                if reason_text:
                    reasons[code] = reason_text
    except Exception as e:
        print(f"[涨停复盘] 拉取失败: {e}")
    data = {'plates': out, 'reasons': reasons, 'date': fupan_date}
    if out:
        # 拉取成功 → 更新内存 + 落盘(重启不丢)
        with _FUPAN_LOCK:
            _FUPAN_CACHE['ts'] = now
            _FUPAN_CACHE['data'] = data
        _save_fupan_file(data)
        return data
    # 拉取失败或为空 → 回退本地归档中最新一天，并补进内存避免重复回源
    archive = _load_fupan_archive()
    if archive:
        latest = max(archive.keys())
        local = dict(archive[latest])
        local['date'] = latest
        if local.get('plates'):
            with _FUPAN_LOCK:
                _FUPAN_CACHE['ts'] = now
                _FUPAN_CACHE['data'] = local
            return local
    return data


# 板块代码归一化：涨停复盘板块(ZSCode体系, 如 801881)与精选板块(ZhiShuRanking体系, 如 801085)
# 代码不一致，而爆发原因接口只认精选板块代码。构建 名称->精选代码 映射(含复盘板块主名/子名别名)，缓存300秒。
_KPL_PLATE_ALIAS_CACHE = {'ts': 0.0, 'data': None}
_KPL_PLATE_ALIAS_LOCK = threading.Lock()


def fetch_kpl_plate_alias_map():
    """返回 {板块名/别名: 精选板块代码}，用于把复盘板块名(如 DeepSeek)解析到精选板块(人工智能)。"""
    now = time.time()
    with _KPL_PLATE_ALIAS_LOCK:
        if _KPL_PLATE_ALIAS_CACHE['data'] is not None and now - _KPL_PLATE_ALIAS_CACHE['ts'] < 300:
            return _KPL_PLATE_ALIAS_CACHE['data']
    exact = {}
    try:
        req = urllib.request.Request(KPL_SECTORS_URL, headers=KPL_SECTORS_HEADERS)
        with urllib.request.urlopen(req, timeout=10) as resp:
            d = json.loads(resp.read().decode('utf-8'))
        for e in (d.get('list') or []):
            if isinstance(e, list) and len(e) >= 2 and e[1]:
                exact[str(e[1])] = str(e[0])
    except Exception as ex:
        print(f"[爆发原因] 精选板块列表拉取失败: {ex}")
    alias = dict(exact)
    # 复盘板块名带括号，如 '人工智能(DeepSeek)'：把子名/主名也映射到精选板块代码
    try:
        req2 = urllib.request.Request(KPL_FUPAN_URL, headers=KPL_SECTORS_HEADERS)
        with urllib.request.urlopen(req2, timeout=10) as resp2:
            d2 = json.loads(resp2.read().decode('utf-8'))
        for e in (d2.get('list') or []):
            if not isinstance(e, dict):
                continue
            zn = str(e.get('ZSName') or '')
            if not zn:
                continue
            main = zn.split('(')[0].split('（')[0]
            inner = ''
            for a, b in (('(', ')'), ('（', '）')):
                if a in zn and b in zn:
                    inner = zn.split(a, 1)[1].split(b, 1)[0]
                    break
            hit = exact.get(zn) or exact.get(main) or exact.get(inner) or ''
            if hit:
                for cand in (zn, main, inner):
                    if cand:
                        alias.setdefault(cand, hit)
    except Exception as ex:
        print(f"[爆发原因] 复盘板块名拉取失败: {ex}")
    if exact:
        with _KPL_PLATE_ALIAS_LOCK:
            _KPL_PLATE_ALIAS_CACHE['ts'] = now
            _KPL_PLATE_ALIAS_CACHE['data'] = alias
    return alias


def fetch_zt_plate_counts():
    """实时涨停列表中每只个股自带 s[19]=板块代码、s[20]=该板块涨停数，
    直接汇总接口返回的官方板块涨停数，返回 {counts_by_code, counts_by_name, total, time}"""
    now = time.time()
    with _ZT_COUNT_LOCK:
        if _ZT_COUNT_CACHE['data'] is not None and now - _ZT_COUNT_CACHE['ts'] < 30:
            return _ZT_COUNT_CACHE['data']
    counts_by_code = {}   # 板块代码 -> 涨停数
    counts_by_name = {}   # 板块名 -> 涨停数(辅助，按主板块名)
    stocks = []           # 实时涨停个股明细(含 s[12] 所属板块)
    seen = set()
    total = 0
    for pid in range(1, 6):
        url = KPL_ZT_URL.format(dev=int(now * 1000) % 1000000, pid=pid)
        try:
            req = urllib.request.Request(url, headers=KPL_SECTORS_HEADERS)
            with urllib.request.urlopen(req, timeout=10) as resp:
                j = json.loads(resp.read().decode('utf-8'))
        except Exception as e:
            print(f"[实时涨停] PidType={pid} 拉取失败: {e}")
            continue
        info = j.get('info') or []
        if not info or not isinstance(info[0], list):
            continue
        for s in info[0]:
            code = s[0] if len(s) > 0 else ''
            if code and code in seen:
                continue
            if code:
                seen.add(code)
            total += 1
            plate_code = s[19] if len(s) > 19 else ''
            plate_zt = s[20] if len(s) > 20 else 0
            try:
                plate_zt = int(plate_zt)
            except (TypeError, ValueError):
                plate_zt = 0
            if plate_code:
                counts_by_code[plate_code] = plate_zt
            # 主板块名取涨停原因字段 s[5](如“数字经济”)，与板块代码 s[19] 对应
            plate_name = s[5] if len(s) > 5 else ''
            if plate_name:
                counts_by_name[plate_name] = plate_zt
            stocks.append({
                'code': code,
                'name': s[1] if len(s) > 1 else '',
                'time': int(s[4]) if len(s) > 4 else 0,
                'plates': s[12] if len(s) > 12 else '',
                'lianban': pid,
                'change': s[22] if len(s) > 22 else 0,
                'fengdan': s[6] if len(s) > 6 else 0,
            })
    fupan = fetch_fupan_plate_map()
    data = {
        'counts_by_code': counts_by_code,
        'counts_by_name': counts_by_name,
        'stocks': stocks,
        'fupan_plates': fupan.get('plates', {}),
        'fupan_reasons': fupan.get('reasons', {}),
        'fupan_date': fupan.get('date', ''),
        'total': total,
        'time': int(now),
    }
    if total > 0:
        with _ZT_COUNT_LOCK:
            _ZT_COUNT_CACHE['ts'] = now
            _ZT_COUNT_CACHE['data'] = data
    return data

# 开盘啦涨停题材接口 (apphis: 历史复盘, apphq: 当日)
KPTT_URLS = (
    'https://apphis.kaipanla.com/w1/api/index.php',
    'https://apphq.kaipanla.com/w1/api/index.php',
)
KPTT_BODY = ('a=GetZhangTingTianTi_W47&c=FuPanLa&PhoneOSNew=1'
             '&DeviceID=676620cb-25ad-3b5d-be49-7e148f52a344'
             '&VerSion=6.4.20.1&Date={date}&Red=0&apiv=w49&')
KPTT_HEADERS = {
    'User-Agent': 'Dalvik/2.1.0 (Linux; U; Android 9; CLS-AL00 Build/PQ3A.190605.06171433)',
    'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
}


def ensure_cache_dir():
    if not os.path.exists(CACHE_DIR):
        os.makedirs(CACHE_DIR)


def get_index_cache_path(date):
    return os.path.join(CACHE_DIR, f'index_{date}.json')


def get_plate_stocks_cache_path(date):
    return os.path.join(CACHE_DIR, f'plate_stocks_{date}.json')


def get_downlimit_cache_path(date):
    return os.path.join(CACHE_DIR, f'downlimit_{date}.json')


def get_daily_extra_cache_path(date):
    return os.path.join(CACHE_DIR, f'daily_extra_{date}.json')


def read_index_cache(date):
    path = get_index_cache_path(date)
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None
    return None


def read_plate_stocks_cache(date):
    path = get_plate_stocks_cache_path(date)
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None
    return None


def write_index_cache(date, data):
    ensure_cache_dir()
    path = get_index_cache_path(date)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        return True
    except Exception as e:
        print(f"[缓存] 写入失败: {e}")
        return False


def write_plate_stocks_cache(date, data):
    ensure_cache_dir()
    path = get_plate_stocks_cache_path(date)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        return True
    except Exception as e:
        print(f"[缓存] 涨停个股写入失败: {e}")
        return False


def read_downlimit_cache(date):
    path = get_downlimit_cache_path(date)
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None
    return None


def write_downlimit_cache(date, data):
    ensure_cache_dir()
    path = get_downlimit_cache_path(date)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        return True
    except Exception as e:
        print(f"[缓存] 跌停数据写入失败: {e}")
        return False


def read_daily_extra_cache(date):
    path = get_daily_extra_cache_path(date)
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None
    return None


def write_daily_extra_cache(date, data):
    ensure_cache_dir()
    path = get_daily_extra_cache_path(date)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        return True
    except Exception as e:
        print(f"[缓存] 每日额外数据写入失败: {e}")
        return False


# ========== 涨停题材(开盘啦)缓存 ==========
def get_kptt_cache_path(date):
    return os.path.join(CACHE_DIR, f'kptt_{date}.json')


def read_kptt_cache(date):
    path = get_kptt_cache_path(date)
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None
    return None


def write_kptt_cache(date, data):
    ensure_cache_dir()
    path = get_kptt_cache_path(date)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        return True
    except Exception as e:
        print(f"[缓存] 涨停题材写入失败: {e}")
        return False


# ========== 板块爆发原因缓存 ==========
BOOM_CACHE_FILE = os.path.join(CACHE_DIR, 'boom_reasons.json')
BOOM_CACHE_LOCK = threading.Lock()


def read_boom_cache():
    if os.path.exists(BOOM_CACHE_FILE):
        try:
            with open(BOOM_CACHE_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def write_boom_cache(data):
    ensure_cache_dir()
    try:
        # 先写临时文件再替换，避免并发读到半截内容
        tmp = BOOM_CACHE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, BOOM_CACHE_FILE)
    except Exception as e:
        print(f"[缓存] 爆发原因写入失败: {e}")


def _norm_date(s):
    """把 '2026-12-11' / '20261211' 统一成 'YYYYMMDD'，无效返回空串。"""
    if not s:
        return ''
    return str(s).replace('-', '').replace('/', '')[:8]


def fetch_kptt(date):
    """拉取指定日期的涨停题材数据(date=YYYYMMDD)。
    历史日期走 apphis，当日 apphis 返回空时回退 apphq。
    仅当接口返回的 Date 与请求日期一致时才视为有效(否则 KPL 会回退上一交易日数据)，返回 None。"""
    date_dash = f'{date[:4]}-{date[4:6]}-{date[6:]}'
    body = KPTT_BODY.format(date=date_dash).encode('utf-8')
    for url in KPTT_URLS:
        try:
            req = urllib.request.Request(url, data=body, headers=KPTT_HEADERS, method='POST')
            with urllib.request.urlopen(req, timeout=15) as resp:
                result = json.loads(resp.read().decode('utf-8'))
        except Exception as e:
            print(f"[涨停题材] {url} 拉取失败: {e}")
            continue
        if not result.get('StockList'):
            continue
        # 校验返回日期与请求日期一致，避免把上一交易日数据缓存成目标日
        if _norm_date(result.get('Date')) == date:
            return result
        print(f"[涨停题材] {date} 接口返回日期 {result.get('Date')}，数据未就绪，跳过")
    return None


# ========== 通达信联动函数 ==========
def find_tdx_from_process():
    """从运行中的通达信进程获取路径"""
    try:
        import psutil
        for proc in psutil.process_iter(['name', 'exe']):
            if proc.info['name'] and proc.info['name'].lower() in ('tdxw.exe', 'tdx.exe'):
                return proc.info['exe']
    except ImportError:
        pass
    except:
        pass
    try:
        result = subprocess.run(
            'wmic process where "name=\'TdxW.exe\'" get ExecutablePath /value',
            capture_output=True, text=True, timeout=5, shell=True
        )
        for line in result.stdout.strip().split('\n'):
            line = line.strip()
            if line.startswith("ExecutablePath="):
                path = line.split("=", 1)[1].strip()
                if path and os.path.isfile(path):
                    return path
    except:
        pass
    return None


def find_tdx_path():
    """查找通达信安装路径"""
    p = find_tdx_from_process()
    if p:
        return p
    common_paths = [
        r"C:\new_tdx\TdxW.exe",
        r"D:\new_tdx\TdxW.exe",
        r"E:\new_tdx\TdxW.exe",
        r"F:\new_tdx\TdxW.exe",
        r"C:\tdx\TdxW.exe",
        r"D:\tdx\TdxW.exe",
        r"C:\Program Files\new_tdx\TdxW.exe",
        r"D:\Program Files\new_tdx\TdxW.exe",
        r"C:\通达信\TdxW.exe",
        r"D:\通达信\TdxW.exe",
    ]
    for p in common_paths:
        if os.path.isfile(p):
            return p
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")
        i = 0
        while True:
            try:
                subkey_name = winreg.EnumKey(key, i)
                subkey = winreg.OpenKey(key, subkey_name)
                try:
                    display_name = winreg.QueryValueEx(subkey, "DisplayName")[0]
                    if "通达信" in display_name or "TDX" in display_name.upper():
                        install_loc = winreg.QueryValueEx(subkey, "InstallLocation")[0]
                        exe = os.path.join(install_loc, "TdxW.exe")
                        if os.path.isfile(exe):
                            return exe
                except:
                    pass
                winreg.CloseKey(subkey)
                i += 1
            except:
                break
        winreg.CloseKey(key)
    except:
        pass
    return None


def is_tdx_running():
    """检测通达信是否在运行"""
    try:
        result = subprocess.run(
            'tasklist /FI "IMAGENAME eq TdxW.exe" /NH',
            capture_output=True, text=True, timeout=5, shell=True
        )
        return "TdxW.exe" in result.stdout
    except:
        return False


def find_tdx_hwnd_by_pid():
    """通过进程ID查找通达信主窗口"""
    try:
        result = subprocess.run(
            'tasklist /FI "IMAGENAME eq TdxW.exe" /FO CSV /NH',
            capture_output=True, text=True, timeout=5, shell=True
        )
        pids = []
        for line in result.stdout.strip().split('\n'):
            parts = line.strip().strip('"').split('","')
            if len(parts) >= 2 and 'TdxW' in parts[0]:
                try:
                    pids.append(int(parts[1]))
                except:
                    pass
        if not pids:
            return 0
        best_hwnd = 0
        best_area = 0
        found = [best_hwnd, best_area]
        def enum_cb(hwnd, _):
            pid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids and user32.IsWindowVisible(hwnd):
                rect = ctypes.wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                area = (rect.right - rect.left) * (rect.bottom - rect.top)
                if area > found[1]:
                    found[0] = hwnd
                    found[1] = area
            return True
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
        return found[0]
    except:
        return 0


def open_tdx_stock(market, code):
    """打开通达信个股 - 激活通达信窗口后模拟键盘输入股票代码"""
    global TDX_PATH
    if not TDX_PATH:
        TDX_PATH = find_tdx_path()

    running = is_tdx_running()
    if not running:
        if not TDX_PATH:
            return {"ok": False, "msg": "通达信未运行且未找到安装路径"}
        try:
            subprocess.Popen([TDX_PATH])
            time.sleep(3)
            running = is_tdx_running()
            if not running:
                return {"ok": False, "msg": "通达信启动失败"}
        except Exception as e:
            return {"ok": False, "msg": "启动通达信失败: " + str(e)}

    hwnd = find_tdx_hwnd_by_pid()
    if not hwnd:
        return {"ok": False, "msg": "未找到通达信窗口"}

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.2)

    user32.SetForegroundWindow(hwnd)
    time.sleep(0.3)

    # ESC清空输入
    ctypes.windll.user32.keybd_event(0x1B, 0, 0, 0)
    ctypes.windll.user32.keybd_event(0x1B, 0, 2, 0)
    time.sleep(0.05)

    # 输入股票代码
    for ch in code:
        vk = ord(ch)
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
        time.sleep(0.03)

    # 回车确认
    time.sleep(0.05)
    ctypes.windll.user32.keybd_event(0x0D, 0, 0, 0)
    ctypes.windll.user32.keybd_event(0x0D, 0, 2, 0)

    return {"ok": True, "msg": "已切换到 " + code}


class ProxyHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIRECTORY, **kwargs)

    def do_GET(self):
        # 根路径直接打开市场动向主页(避免bat中百分号被cmd当作变量展开)
        if self.path in ('/', '/index.html'):
            self.path = '/市场动向.html'
        # 通达信联动: /open?code=600000&market=1
        if self.path.startswith('/open?'):
            self._open_tdx()
            return
        # 量能数据: /api/kph_cap
        if self.path == '/api/kph_cap':
            self._proxy_kph_cap()
            return
        # 通达信状态: /tdx_status
        if self.path == '/tdx_status':
            self._tdx_status()
            return
        # 读取指数缓存文件
        if self.path.startswith('/api/index_cache?date='):
            date = self.path.split('date=')[1].split('&')[0]
            self._read_index_cache(date)
            return
        # 读取涨停个股缓存文件
        if self.path.startswith('/api/plate_stocks_cache?date='):
            date = self.path.split('date=')[1].split('&')[0]
            self._read_plate_stocks_cache(date)
            return
        # 读取跌停缓存文件
        if self.path.startswith('/api/downlimit_cache?date='):
            date = self.path.split('date=')[1].split('&')[0]
            self._read_downlimit_cache(date)
            return
        # 读取每日额外数据缓存文件(量能+连板统计)
        if self.path.startswith('/api/daily_extra_cache?date='):
            date = self.path.split('date=')[1].split('&')[0]
            self._read_daily_extra_cache(date)
            return
        # 涨停题材(开盘啦)：本地缓存优先，缺失/force 才联网
        if self.path.startswith('/api/kptt'):
            self._api_kptt()
            return
        # 精选板块(开盘红实时强度)
        if self.path == '/api/kpl_sectors' or self.path.startswith('/api/kpl_sectors?'):
            self._proxy_kpl_sectors()
            return
        # 板块爆发原因
        if self.path.startswith('/api/boom_reason'):
            self._api_boom_reason()
            return
        # 爆发原因本地缓存
        if self.path.startswith('/api/boom_cache'):
            self._api_boom_cache()
            return
        # 盘中实时板块涨停家数
        if self.path.startswith('/api/zt_counts'):
            self._api_zt_counts()
            return
        # 涨停复盘个股概念/原因(按日期取本地归档缓存)
        if self.path.startswith('/api/fupan'):
            self._api_fupan()
            return
        # 检查是否是代理请求
        for local_path, remote_url in PROXY_ROUTES.items():
            if self.path.startswith(local_path):
                query = self.path[len(local_path):]
                target_url = remote_url + query
                self._proxy_request(target_url)
                return
        # 其他请求按静态文件处理
        super().do_GET()

    def do_POST(self):
        if self.path == '/api/kph_market':
            self._proxy_kph()
        elif self.path == '/api/kph_mood':
            self._proxy_kph_mood()
        elif self.path == '/api/index_cache':
            self._write_index_cache()
        elif self.path == '/api/plate_stocks_cache':
            self._write_plate_stocks_cache()
        elif self.path == '/api/downlimit_cache':
            self._write_downlimit_cache()
        elif self.path == '/api/daily_extra_cache':
            self._write_daily_extra_cache()
        else:
            self.send_error(404)

    def _read_index_cache(self, date):
        """读取指数缓存文件"""
        data = read_index_cache(date)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        if data:
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
        else:
            self.wfile.write(b'null')

    def _write_index_cache(self):
        """写入指数缓存文件"""
        try:
            length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(length)
            data = json.loads(body.decode('utf-8'))
            date = data.get('date', '')
            if date:
                write_index_cache(date, data)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))

    def _read_plate_stocks_cache(self, date):
        """读取涨停个股缓存文件"""
        data = read_plate_stocks_cache(date)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        if data:
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
        else:
            self.wfile.write(b'null')

    def _write_plate_stocks_cache(self):
        """写入涨停个股缓存文件"""
        try:
            length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(length)
            data = json.loads(body.decode('utf-8'))
            date = data.get('date', '')
            if date:
                write_plate_stocks_cache(date, data)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))

    def _read_downlimit_cache(self, date):
        """读取跌停缓存文件"""
        data = read_downlimit_cache(date)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        if data:
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
        else:
            self.wfile.write(b'null')

    def _write_downlimit_cache(self):
        """写入跌停缓存文件"""
        try:
            length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(length)
            data = json.loads(body.decode('utf-8'))
            date = data.get('date', '')
            if date:
                write_downlimit_cache(date, data)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))

    def _read_daily_extra_cache(self, date):
        """读取每日额外数据缓存文件(量能+连板统计)"""
        data = read_daily_extra_cache(date)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        if data:
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
        else:
            self.wfile.write(b'null')

    def _write_daily_extra_cache(self):
        """写入每日额外数据缓存文件(量能+连板统计)"""
        try:
            length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(length)
            data = json.loads(body.decode('utf-8'))
            date = data.get('date', '')
            if date:
                write_daily_extra_cache(date, data)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))

    def _api_kptt(self):
        """涨停题材(开盘啦)：GET /api/kptt?date=YYYY-MM-DD[&force=1]"""
        try:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            date = params.get('date', [''])[0].replace('-', '')
            force = params.get('force', ['0'])[0] in ('1', 'true', 'True')
            if len(date) != 8 or not date.isdigit():
                raise ValueError('date 参数需为 YYYYMMDD 或 YYYY-MM-DD')

            data = None
            from_cache = False
            if not force:
                cached = read_kptt_cache(date)
                # 缓存里的 Date 必须等于请求日期，否则是错位脏数据，丢弃并重拉
                if cached is not None and _norm_date(cached.get('Date')) == date:
                    data = cached
                    from_cache = True
            if data is None:
                fetched = fetch_kptt(date)
                if fetched is not None:
                    data = fetched
                    write_kptt_cache(date, data)
                else:
                    # 目标日数据尚未发布(盘中/未收盘)，返回空占位且不缓存，下次加载自动重试
                    date_dash = f'{date[:4]}-{date[4:6]}-{date[6:]}'
                    data = {'StockList': [], 'ZhuShuList': [],
                            'Date': date_dash, 'date': date_dash, 'errcode': '0'}

            body = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            print(f"[涨停题材] {date} {'缓存' if from_cache else '联网'} 返回 {len(data.get('ZhuShuList') or [])} 个板块")
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}, ensure_ascii=False).encode('utf-8'))

    def _open_tdx(self):
        """打开通达信个股"""
        try:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            code = params.get('code', [''])[0]
            market = params.get('market', ['1'])[0]
            if not code:
                result = {"ok": False, "msg": "缺少code参数"}
            else:
                result = open_tdx_stock(market, code)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'ok': False, 'msg': str(e)}, ensure_ascii=False).encode('utf-8'))

    def _tdx_status(self):
        """检查通达信状态"""
        global TDX_PATH
        running = is_tdx_running()
        path = TDX_PATH or find_tdx_path() or ''
        result = {"running": running, "path": path}
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))

    def _api_boom_reason(self):
        """板块爆发原因：GET /api/boom_reason?code=板块代码&name=板块名&date=YYYYMMDD
        拉取后按 日期+板块名 缓存到 cache/boom_reasons.json"""
        try:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            code = params.get('code', [''])[0]
            name = params.get('name', [''])[0]
            date = params.get('date', [''])[0].replace('-', '') or time.strftime('%Y%m%d')
            if not code:
                raise ValueError('缺少code参数')

            def _fetch_boom(c):
                u = KPL_BOOM_URL.format(code=c, ts=int(time.time()))
                rq = urllib.request.Request(u, headers=KPL_BOOM_HEADERS)
                with urllib.request.urlopen(rq, timeout=10) as rp:
                    return json.loads(rp.read().decode('utf-8'))

            used_code = code
            j = _fetch_boom(code)
            reason = j.get('BoomReason') or j.get('Title') or ''
            # 复盘板块代码在爆发原因接口无效(如 801881 人工智能(DeepSeek)) →
            # 用板块名归一化到精选板块代码(如 801085 人工智能)重试
            if not reason and name:
                try:
                    alt = fetch_kpl_plate_alias_map().get(name.strip(), '')
                except Exception:
                    alt = ''
                if alt and alt != code:
                    try:
                        j2 = _fetch_boom(alt)
                        r2 = j2.get('BoomReason') or j2.get('Title') or ''
                        if r2:
                            j, reason, used_code = j2, r2, alt
                    except Exception:
                        pass
            result = {
                'code': code,
                'boom_code': used_code,
                'name': name,
                'date': date,
                'is_boom': j.get('IsBoom', 0),
                'title': j.get('Title', ''),
                'boom_reason': reason,
                'zt_num': j.get('ZTNum', 0),
            }
            # 有原因且有板块名才写入本地缓存(按日期归档，加锁避免并发丢写)
            if reason and name:
                with BOOM_CACHE_LOCK:
                    cache = read_boom_cache()
                    day = cache.setdefault(date, {})
                    day[name] = {'code': used_code, 'reason': reason, 'ts': int(time.time())}
                    write_boom_cache(cache)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))
        except Exception as e:
            self.send_response(502)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}, ensure_ascii=False).encode('utf-8'))

    def _api_zt_counts(self):
        """盘中实时板块涨停家数：GET /api/zt_counts"""
        try:
            body = json.dumps(fetch_zt_plate_counts(), ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_response(502)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}, ensure_ascii=False).encode('utf-8'))

    def _api_fupan(self):
        """按日期取涨停复盘个股概念/原因：GET /api/fupan?date=YYYYMMDD"""
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            date = (qs.get('date') or [''])[0]
            body = json.dumps(get_fupan_by_date(date), ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_response(502)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}, ensure_ascii=False).encode('utf-8'))

    def _api_boom_cache(self):
        """返回本地爆发原因缓存(按日期+板块名)"""
        try:
            body = json.dumps(read_boom_cache(), ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}, ensure_ascii=False).encode('utf-8'))

    def _proxy_kpl_sectors(self):
        """精选板块实时数据代理(开盘红)，支持 ?index=N 分页(接口共244个板块，每页60)"""
        try:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            idx = params.get('index', ['0'])[0]
            if not idx.isdigit():
                idx = '0'
            url = KPL_SECTORS_URL.replace('Index=0', 'Index=%s' % idx, 1)
            req = urllib.request.Request(url, headers=KPL_SECTORS_HEADERS)
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp_data = resp.read()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(resp_data)
        except Exception as e:
            self.send_response(502)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}, ensure_ascii=False).encode('utf-8'))

    def _proxy_kph(self):
        """开盘红大盘异动接口代理"""
        try:
            data_bytes = KPH_BODY.encode('utf-8')
            req = urllib.request.Request(KPH_MARKET_URL, data=data_bytes,
                                         headers=KPH_HEADERS, method='POST')
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp_data = resp.read()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(resp_data)
        except Exception as e:
            self.send_response(502)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))

    def _proxy_kph_mood(self):
        """开盘红市场情绪接口代理"""
        try:
            data_bytes = KPH_MOOD_BODY.encode('utf-8')
            req = urllib.request.Request(KPH_MARKET_URL, data=data_bytes,
                                         headers=KPH_HEADERS, method='POST')
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp_data = resp.read()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(resp_data)
        except Exception as e:
            self.send_response(502)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))

    def _proxy_kph_cap(self):
        """开盘红量能数据接口代理"""
        try:
            req = urllib.request.Request(KPH_CAP_URL, headers=KPH_CAP_HEADERS)
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp_data = resp.read()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(resp_data)
        except Exception as e:
            self.send_response(502)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))

    def _proxy_request(self, url):
        try:
            req = urllib.request.Request(url)
            req.add_header('User-Agent', 'Mozilla/5.0')
            req.add_header('Referer', 'https://xuangubao.com.cn/')
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = resp.read()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(data)
        except Exception as e:
            self.send_response(502)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))

    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        super().end_headers()

    def log_message(self, format, *args):
        print("[HTTP] %s" % (format % args))


if __name__ == '__main__':
    ensure_cache_dir()
    def _startup_sync():
        # 云端同步放后台线程：网络慢时也不阻塞服务启动
        if not sync_cache_from_github():
            _sync_retry_worker()
    threading.Thread(target=_startup_sync, daemon=True).start()
    with http.server.ThreadingHTTPServer(('', PORT), ProxyHandler) as httpd:
        print(f"服务器启动: http://localhost:{PORT}/")
        print(f"代理路由:")
        for k, v in PROXY_ROUTES.items():
            print(f"  GET {k} -> {v}")
        print(f"  POST /api/kph_market -> 大盘异动")
        print(f"  POST /api/kph_mood -> 市场情绪")
        print(f"  GET  /api/kph_cap -> 量能数据")
        print(f"  GET  /api/index_cache?date=YYYYMMDD -> 读取指数缓存")
        print(f"  POST /api/index_cache -> 写入指数缓存")
        print(f"  GET  /api/plate_stocks_cache?date=YYYYMMDD -> 读取涨停个股缓存")
        print(f"  POST /api/plate_stocks_cache -> 写入涨停个股缓存")
        print(f"  GET  /api/daily_extra_cache?date=YYYYMMDD -> 读取每日额外数据缓存(量能+连板)")
        print(f"  POST /api/daily_extra_cache -> 写入每日额外数据缓存(量能+连板)")
        print(f"  GET  /api/kptt?date=YYYY-MM-DD -> 涨停题材(板块/涨停/成交额, 本地缓存优先)")
        print(f"  GET  /api/kpl_sectors -> 精选板块实时(开盘红)")
        print(f"  GET  /open?code=XXXXXX&market=1 -> 通达信联动")
        print(f"  GET  /tdx_status -> 通达信状态")
        print(f"  缓存目录: {CACHE_DIR}")
        print("按 Ctrl+C 停止")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n服务器已停止")
