import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

# Get github token from git credential
r = subprocess.run(
    ["git", "credential", "fill"],
    input="protocol=https\nhost=github.com\n\n",
    capture_output=True,
    text=True,
)
creds = dict(line.split("=", 1) for line in r.stdout.strip().splitlines() if "=" in line)
token = creds.get("password")

if not token:
    print("ERROR: Could not get GitHub token from git credentials")
    sys.exit(1)

repo = "AmirWise/Docsift"
tag = "v0.8.0"

body = """# Docsift v0.8.0 — 3x Faster Lock-Free Parallel Indexing, SWAR Jump & Zero-IO Search Core

[English](#english) | [فارسی](#fa)

---

<a name="english"></a>
## 🚀 English

**Docsift v0.8.0** revolutionizes big-database loading and search speed inside the native **Rust core** (`docsift_core` v0.8.0): adding lock-free multi-core parallel segment hashing, compile-time Persian UTF-8 lookup tables, parallel batch database loading, persistent worker file handles, Whole-Chunk SWAR Jump-to-Match, and zero-IO SWAR row numbering.

### ⚡ Verified Benchmarks on 15.62 GiB / 168.3M Rows (9 Real CSVs)

- **Parallel Batch Folder Open (`docsift_big_open_batch`)**: **1.59 ms** across all 9 CSVs (15.62 GiB / 168.3M rows), non-blocking in background Qt workers
- **3.0x Faster Bloom + Sparse Indexing (`build_index_parallel_fast` + `PERSIAN_U06XX_LUT`)**: **2.54s (824.2 MB/s)** on a 2.05 GiB / 10.36M-row CSV (down from 7.66s / 287 MB/s in v0.7.5!)
- **Millisecond Multi-GB Search Across ALL 15.62 GiB**:
  - Exact mobile query: **50.7 ms** (99.77% blocks skipped)
  - National ID query: **767.1 ms** (94.79% blocks skipped)
  - Common city (`تهران`, 5,000 rows): **1.19s** via Zero-IO Mycroft SWAR row accumulation + persistent worker file handles + Whole-Chunk SWAR Jump
  - Tuned SQLite FTS5 `cache_size` (128 MB) and `mmap_size` (512 MB) for document search

### 📦 Downloads for Windows (64-bit)

| File | Type | Description |
|---|---|---|
| **`Docsift-0.8.0-Setup.exe`** | **Installer (Recommended)** | Standard Windows wizard installer with Desktop shortcut and uninstaller |
| **`Docsift-0.8.0-portable.zip`** | **Portable** | Standalone zero-install archive. Extract and run `Docsift.exe` |

---

<a name="fa"></a>
## 🇮🇷 فارسی

نسخه **Docsift v0.8.0** یک جهش بزرگ در سرعت بارگذاری و جستجوی دیتابیس‌های چندگیگابایتی با ارتقای عمیق **هسته تمام‌بومی Rust** (`docsift_core` v0.8.0) است: ایندکس‌گذاری چندرشته‌ای بدون قفل (Lock-Free)، جدول سریع حروف فارسی در زمان کامپایل، بازکردن موازی کل پوشه دیتابیس، پرش مستقیم SWAR در بافر ۸ مگابایتی و محاسبه شماره ردیف بدون I/O اضافی.

### ✨ دستاوردهای تاییدشده روی ۱۵.۶۲ گیگابایت داده (۹ فایل CSV، ۱۶۸.۳ میلیون ردیف)

- **بازکردن لحظه‌ای کل دیتابیس‌ها (`docsift_big_open_batch`)**: تمام ۹ فایل (۱۵.۶۲ گیگابایت) در **۱.۵۹ میلی‌ثانیه** در پس‌زمینه باز می‌شوند
- **ساخت ایندکس ۳ برابر سریع‌تر (`build_index_parallel_fast` + `PERSIAN_U06XX_LUT`)**: فایل ۲.۰۵ گیگابایتی (۱۰.۳۶ میلیون ردیف) در **۲.۵۴ ثانیه با سرعت ۸۲۴ MB/s** (در مقایسه با ۷.۶۶ ثانیه در نسخه قبل!)
- **جستجوی هم‌زمان روی کل ۱۵.۶۲ گیگابایت (۱۶۸ میلیون ردیف)**:
  - جستجوی شماره موبایل: **۵۰.۷ میلی‌ثانیه** (رد کردن ۹۹.۷۷٪ بلوک‌ها)
  - جستجوی کدملی: **۷۶۷.۱ میلی‌ثانیه** (رد کردن ۹۴.۷۹٪ بلوک‌ها)
  - جستجوی پرتکرار («تهران» با ۵۰۰۰ نتیجه): **۱.۱۹ ثانیه** با نگهداری Handle فایل، پرش SWAR و شمارش سطر ۳۲ بایتی بدون خواندن مجدد دیسک

### 📦 فایل‌های دانلودی ویندوز (۶۴ بیتی)

- **`Docsift-0.8.0-Setup.exe` (پیشنهادی):** فایل نصب‌کننده استاندارد ویندوز.
- **`Docsift-0.8.0-portable.zip`:** نسخه پرتابل و بدون نیاز به نصب.
"""


def create_or_update_release():
    url = f"https://api.github.com/repos/{repo}/releases"
    payload = {
        "tag_name": tag,
        "target_commitish": "main",
        "name": "Docsift v0.8.0 — 3x Faster Lock-Free Rust Indexer, SWAR Jump & Zero-IO BigData Search",
        "body": body,
        "draft": False,
        "prerelease": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"token {token}",
            "User-Agent": "Docsift-Deployer",
            "Accept": "application/vnd.github.v3+json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode())
            print(f"Created release: {data['html_url']}")
            return data["id"], data["upload_url"].split("{")[0], data.get("assets", [])
    except urllib.error.HTTPError as e:
        if e.code == 422:
            print("Release already exists, fetching existing...")
            req_get = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
                headers={
                    "Authorization": f"token {token}",
                    "User-Agent": "Docsift-Deployer",
                    "Accept": "application/vnd.github.v3+json",
                },
            )
            with urllib.request.urlopen(req_get) as resp_get:
                data = json.loads(resp_get.read().decode())
                req_patch = urllib.request.Request(
                    f"https://api.github.com/repos/{repo}/releases/{data['id']}",
                    data=json.dumps(payload).encode("utf-8"),
                    method="PATCH",
                    headers={
                        "Authorization": f"token {token}",
                        "User-Agent": "Docsift-Deployer",
                        "Accept": "application/vnd.github.v3+json",
                        "Content-Type": "application/json",
                    },
                )
                with urllib.request.urlopen(req_patch) as resp_patch:
                    updated = json.loads(resp_patch.read().decode())
                    return updated["id"], updated["upload_url"].split("{")[0], updated.get("assets", [])
        print("HTTP error:", e.code, e.read().decode())
        raise


def delete_existing_asset(asset_id: int, name: str):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}",
        method="DELETE",
        headers={
            "Authorization": f"token {token}",
            "User-Agent": "Docsift-Deployer",
            "Accept": "application/vnd.github.v3+json",
        },
    )
    with urllib.request.urlopen(req):
        print(f"Deleted old asset: {name}")


def upload_asset(rel_id: int, file_path: str, content_type: str, existing_assets: list):
    import http.client
    import ssl

    p = Path(file_path)
    file_size = p.stat().st_size
    filename = p.name

    for asset in existing_assets:
        if asset.get("name") == filename:
            delete_existing_asset(asset["id"], filename)

    print(f"Uploading {filename} ({file_size / (1024*1024):.2f} MB)...")

    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection("uploads.github.com", timeout=600, context=ctx)
    path = f"/repos/{repo}/releases/{rel_id}/assets?name={filename}"

    conn.connect()
    conn.putrequest("POST", path)
    conn.putheader("Authorization", f"token {token}")
    conn.putheader("User-Agent", "Docsift-Deployer")
    conn.putheader("Accept", "application/vnd.github.v3+json")
    conn.putheader("Content-Type", content_type)
    conn.putheader("Content-Length", str(file_size))
    conn.endheaders()

    chunk_size = 1024 * 1024
    uploaded = 0
    with open(p, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            conn.send(chunk)
            uploaded += len(chunk)
            pct = uploaded / file_size * 100
            print(f"\r  {pct:.1f}%", end="", flush=True)

    print()
    response = conn.getresponse()
    res = json.loads(response.read().decode())
    conn.close()
    print(f"Uploaded {filename}: {res.get('browser_download_url')}")


if __name__ == "__main__":
    rel_id, _upload_base, assets = create_or_update_release()
    upload_asset(
        rel_id,
        "dist_installer/Docsift-0.8.0-Setup.exe",
        "application/vnd.microsoft.portable-executable",
        assets,
    )
    upload_asset(
        rel_id,
        "dist_installer/Docsift-0.8.0-portable.zip",
        "application/zip",
        assets,
    )
    print("ALL DONE!")
