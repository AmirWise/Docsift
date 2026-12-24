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
tag = "v0.7.5"

body = """# Docsift v0.7.5 — Hyper-Fast Rust Engine (128 KB Bloom v3 & SWAR), Live DB Editor & Unified UI

[English](#english) | [فارسی](#fa)

---

<a name="english"></a>
## 🚀 English

**Docsift v0.7.5** doubles down on **Rust core performance** (`docsift_core` v0.7.5), introduces **direct inline database editing with Undo/Redo**, simplifies typography to **3 curated Persian+English fonts**, and redesigns the UI around a unified edge-to-edge workspace with clear high-contrast palettes and a dedicated **Light ↔ Dark** toggle on the main header.

### ⚡ What's New in v0.7.5

- **Dramatically Faster Search in Rust**:
  - **128 KB Single-Probe Block-Bloom v3 (`bloom.rs`)**: Eliminates block saturation on massive numeric/Persian DBs (up to **99.95% blocks skipped** -> searches a 2.20 GB / 10.36M row CSV in **1.5 ms – 48.6 ms**!), auto-queued in background when opening files.
  - **8-Byte SWAR Scanning + `docsearch.rs`**: Vectorized `u64` byte prefiltering in `bigdata.rs`, plus multi-core batch document regex search and snippet scoring in Rust.
- **Direct Interactive Database Editing (`Edit DB`, `Ctrl+Z` / `Ctrl+Y` / `Ctrl+S`)**:
  - Toggle **Edit DB** to edit cells directly inside Browse tables, Search results, or Record Inspector with full **Undo / Redo**, saving atomically via Rust (`apply_big_edits`: `<1 ms` in-place patch or 8 MB streaming atomic rewrite) with **✓ Save** or cancelling with **✕ Discard**.
- **Cleaner UI, Contrast Palettes & Curated Fonts**:
  - Unified toolbar strip, high-contrast palettes, **Light ↔ Dark** main-screen switcher (full 8 themes & accent picker inside Settings), and **3 curated bilingual fonts** (**Vazirmatn** default, **Sahel**, **Shabnam**).

### 📦 Downloads for Windows (64-bit)

| File | Type | Description |
|---|---|---|
| **`Docsift-0.7.5-Setup.exe`** | **Installer (Recommended)** | Standard Windows wizard installer with Desktop shortcut and uninstaller |
| **`Docsift-0.7.5-portable.zip`** | **Portable** | Standalone zero-install archive. Extract and run `Docsift.exe` |

---

<a name="fa"></a>
## 🇮🇷 فارسی

نسخه **Docsift v0.7.5** با تمرکز ویژه روی حداکثر استفاده از **Rust**، جهش واقعی سرعت جستجو در دیتابیس‌های چندگیگابایتی، افزودن قابلیت **ویرایش مستقیم دیتابیس با Undo/Redo**، پالت رنگی خوانا و رابط کاربری یکپارچه و ساده منتشر شد.

### ✨ ویژگی‌های جدید نسخه 0.7.5

- **سرعت بسیار بالاتر با هسته توسعه‌یافته Rust**:
  - **فیلتر Block-Bloom v3 (بلوک‌های ۱۲۸ کیلوبایتی)**: حل کامل مشکل اشباع بلوک‌ها و پرش تا **۹۹.۹۵٪** بلوک‌ها (جستجو در فایل ۲.۲ گیگابایتی ۱۰ میلیون ردیفی در **۱.۵ تا ۴۸ میلی‌ثانیه**!) + ساخت خودکار ایندکس در پس‌زمینه.
  - **اسکن SWAR و ماژول `docsearch.rs`**: پردازش ۸ بایتی در هر سیکل برای اسکن خام و اجرای موازی جستجوی Regex و امتیازدهی اسناد در Rust.
- **ویرایش مستقیم دیتابیس با Undo / Redo**:
  - با زدن دکمه **ویرایش** وارد حالت ویرایش شوید، خانه‌های جدول یا پنل جزئیات را تغییر دهید، از **برگشت (`Ctrl+Z`)** و **جلو (`Ctrl+Y`)** استفاده کنید و با زدن تیک (**ذخیره**) تغییرات را مستقیماً توسط Rust در فایل ذخیره (یا با ضربدر لغو) کنید.
- **رابط کاربری یکپارچه، فونت‌های محدود دوزبانه و سوییچ سریع Light/Dark**:
  - حذف کارت‌های شلوغ و جزیره‌ای، پالت‌های پرکنتراست و خوانا، دکمه **تغییر سریع حالت روشن و تاریک** در صفحه اصلی (و ۸ تم کامل در تنظیمات) و فقط فونت‌های دوزبانه استاندارد (**وزیرمتن پیش‌فرض، ساحل، شبنم**).

### 📦 فایل‌های دانلودی ویندوز (۶۴ بیتی)

- **`Docsift-0.7.5-Setup.exe` (پیشنهادی):** فایل نصب‌کننده استاندارد ویندوز.
- **`Docsift-0.7.5-portable.zip`:** نسخه پرتابل و بدون نیاز به نصب.
"""


def create_or_update_release():
    url = f"https://api.github.com/repos/{repo}/releases"
    payload = {
        "tag_name": tag,
        "target_commitish": "main",
        "name": "Docsift v0.7.5 — 128 KB Bloom v3 Rust Search, Live DB Editor & Unified UI",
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
        "dist_installer/Docsift-0.7.5-Setup.exe",
        "application/vnd.microsoft.portable-executable",
        assets,
    )
    upload_asset(
        rel_id,
        "dist_installer/Docsift-0.7.5-portable.zip",
        "application/zip",
        assets,
    )
    print("ALL DONE!")
