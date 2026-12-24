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
tag = "v0.7.0"

body = """# Docsift v0.7.0 — Millisecond Bloom Big Data Search, 8 Themes & Vazirmatn UI

[English](#english) | [فارسی](#fa)

---

<a name="english"></a>
## 🚀 English

**Docsift v0.7.0** massively upgrades Big Data search speed, multi-file concurrency, visual polish, and customization — powered by a **zero-allocation multi-core Rust engine** (`docsift_core` v0.7.0) and a new **bit-sliced Block-Bloom Accelerator (`.dblm`)** alongside bundled typography (**Vazirmatn**, **Sahel**, **Inter**, **JetBrains Mono**) and **8 curated themes + custom accent picker**.

### ⚡ What's New in v0.7.0

- **Ultra-Fast Concurrent Multi-File Big Data Search (Unlimited DB Size)**:
  - **Bit-Sliced Block-Bloom Accelerator (`.dblm`)**: Click **⚡ Build Fast Index** once to build `.didx + .dblm` in a single sequential pass; subsequent multi-GB searches skip 99%+ of non-matching 512 KB blocks and finish in **milliseconds**.
  - **1+ GB/s Zero-Allocation Cold Scan & Fair Multi-File Scheduling**: Round-robin chunk interleaving ensures **all selected files** are searched simultaneously without one file starving others, streaming results live into the table at 60fps with per-file hit counts and **Unlimited (All)** mode.
  - **No 50 GB Limit**: Removed file-size caps across both Documents and Big Data modes for massive enterprise databases.
- **Redesigned Modern UI, 8 Themes & Bundled Fonts**:
  - **Default Font `Vazirmatn` + Bundled Fonts**: Bundled `Vazirmatn`, `Sahel`, `Inter`, and `JetBrains Mono` (plus any system font), adjustable font size (`8–18 pt`), and table density (`Compact` / `Comfortable` / `Spacious`).
  - **8 Color Themes + Custom Accent Color**: Obsidian Dark, Clean Light, Midnight Nord, Warm Paper, Emerald Forest, Royal Violet, Crimson Slate, Amber Espresso, plus one-click custom accent color picker.
  - **In-Cell Search Highlighting & Clean Header**: Matched terms highlight directly inside grid cells (`QTextLayout` delegate), with a streamlined workspace mode pill and elevated result cards.

### 📦 Downloads for Windows (64-bit)

| File | Type | Description |
|---|---|---|
| **`Docsift-0.7.0-Setup.exe`** | **Installer (Recommended)** | Standard Windows wizard installer with Desktop shortcut and uninstaller |
| **`Docsift-0.7.0-portable.zip`** | **Portable** | Standalone zero-install archive. Extract and run `Docsift.exe` |

---

<a name="fa"></a>
## 🇮🇷 فارسی

نسخه **Docsift v0.7.0** با بازطراحی کامل رابط کاربری، ارتقای چشمگیر سرعت موتور **Rust** و اضافه شدن ایندکس **Block-Bloom** آماده شد تا دیتابیس‌های بسیار حجیم (بدون محدودیت ۵۰ گیگابایت) را به‌صورت هم‌زمان بین تمام فایل‌ها در چند میلی‌ثانیه جستجو کند.

### ✨ ویژگی‌های جدید نسخه 0.7.0

- **سرعت بسیار بالا و جستجوی هم‌زمان بین تمام فایل‌ها (بدون محدودیت حجم)**:
  - **شتاب‌دهنده Block-Bloom (`.dblm`)**: با زدن دکمه **⚡ ساخت ایندکس سریع**، دیتابیس‌های چندگیگابایتی با پرش هوشمند از بلوک‌های غیرمرتبط در چند میلی‌ثانیه جستجو می‌شوند.
  - **نمایش زنده نتایج و عدالت بین فایل‌ها**: جستجو به‌صورت هم‌زمان و Round-Robin بین همه فایل‌های انتخاب‌شده اجرا می‌شود تا هیچ فایلی از قلم نیفتد؛ همراه با نمایش زنده ردیف‌ها، سرعت خواندن (`MB/s`) و حالت **نامحدود (همه)**.
  - **حذف محدودیت ۵۰ گیگابایت**: رفع سقف حجم در تنظیمات و موتور پردازش برای دیتابیس‌های سازمانی بزرگ.
- **رابط کاربری مدرن‌تر، ۸ پوسته رنگی و فونت پیش‌فرض وزیرمتن**:
  - **فونت پیش‌فرض وزیرمتن (Vazirmatn)** همراه با **ساحل (Sahel)**، **Inter** و **JetBrains Mono** + امکان انتخاب تمام فونت‌های سیستم و تغییر اندازه فونت و تراکم جدول.
  - **۸ تم رنگی + انتخاب رنگ دلخواه (Accent)**: تاریک، روشن، نورد، کاغذی، زمردی، بنفش رویال، زرشکی و کهربایی + انتخابگر رنگ آزاد.
  - **هایلایت درون سلول جدول و نوار بالایی تمیزتر**: نمایش رنگی عبارت‌های پیدا شده داخل هر سلول جدول و کارت‌های مدرن‌تر نتایج.

### 📦 فایل‌های دانلودی ویندوز (۶۴ بیتی)

- **`Docsift-0.7.0-Setup.exe` (پیشنهادی):** فایل نصب‌کننده استاندارد ویندوز.
- **`Docsift-0.7.0-portable.zip`:** نسخه پرتابل و بدون نیاز به نصب.
"""


def create_or_update_release():
    url = f"https://api.github.com/repos/{repo}/releases"
    payload = {
        "tag_name": tag,
        "target_commitish": "main",
        "name": "Docsift v0.7.0 — Millisecond Bloom Big Data Search, 8 Themes & Vazirmatn UI",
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
        "dist_installer/Docsift-0.7.0-Setup.exe",
        "application/vnd.microsoft.portable-executable",
        assets,
    )
    upload_asset(
        rel_id,
        "dist_installer/Docsift-0.7.0-portable.zip",
        "application/zip",
        assets,
    )
    print("ALL DONE!")
