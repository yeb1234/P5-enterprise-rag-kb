"""走一遍 MinerU 4.2 异步 Tasks API 的完整流程，确认接入需要的每一步。

流程（4.1+）：创建任务声明文件 → 按服务端给的上传链接传内容 → 轮询 → 下载。
不猜 schema，每步都把响应打出来。
"""
import json
import sys
import time

import requests

BASE = "http://127.0.0.1:12800"
PDF = "docs/assets/mineru-sample.pdf"


def show(label, obj):
    print(f"\n--- {label} ---")
    print(json.dumps(obj, ensure_ascii=False, indent=2)[:1800])


def main():
    data = open(PDF, "rb").read()
    print(f"file bytes={len(data)}")

    r = requests.post(f"{BASE}/v1/tasks", json={
        "tier": "basic",
        "ocr_mode": "auto",
        "output_formats": ["default"],
        "files": [{"file_name": "sample.pdf", "bytes": len(data)}],
    }, timeout=30)
    print("create status", r.status_code)
    created = r.json()
    show("create", created)

    task_id = created["task_id"]
    f = created["files"][0]
    up = f["upload"]
    print(f"\nupload url={up['url']} headers={up['headers']}")

    t0 = time.time()
    ur = requests.put(up["url"], data=data, headers=up["headers"], timeout=120)
    print("upload status", ur.status_code, f"({time.time()-t0:.1f}s)")
    if ur.status_code >= 300:
        print(ur.text[:500])

    deadline = time.time() + 300
    detail = None
    while time.time() < deadline:
        d = requests.get(f"{BASE}/v1/tasks/{task_id}", timeout=30).json()
        st = d.get("status")
        prog = d.get("progress") or {}
        print(f"  poll status={st} progress={prog}")
        if st in ("completed", "partial", "failed", "canceled"):
            detail = d
            break
        time.sleep(2)

    if detail is None:
        print("TIMEOUT")
        return 1
    show("final detail", detail)
    print(f"\ntotal wall={time.time()-t0:.1f}s")

    # 下载第一个文件的产物，看目录结构
    fd = detail["files"][0]
    print("\nfile detail keys:", list(fd.keys()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
