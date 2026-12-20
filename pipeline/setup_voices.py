# -*- coding: utf-8 -*-
"""联调一次性配置：上传示例音色 preset + 建人物库绑定（幂等，可重复跑）。"""
import json
import sys

import requests

BASE = "http://127.0.0.1:7860/api/v1"
EX = r"D:\ai-tts\indextts2-studio\examples"

# 角色 → 参考音频（示例库里的两段人声；旁白复用男声）
ROLES = {
    "阿澈": f"{EX}\\voice_01.wav",
    "小谷": f"{EX}\\voice_06.wav",
    "旁白": f"{EX}\\voice_01.wav",
}

existing = set(requests.get(BASE + "/presets").json()["presets"])

for name, wav in ROLES.items():
    if name in existing:
        print(f"preset 已存在：{name}")
        continue
    with open(wav, "rb") as f:
        r = requests.post(BASE + "/presets",
                          data={"name": name.encode("utf-8")},
                          files={"prompt_audio": (name + ".wav", f, "audio/wav")},
                          timeout=60)
    print(("OK " if r.ok else "FAIL ") + name, r.status_code, r.text[:120])

# 取每个 preset 的 ref 标识，建人物库
existing = set(requests.get(BASE + "/presets").json()["presets"])
chars = {c["name"] for c in
         requests.get(BASE + "/lf/characters").json()["items"]}

for name in ROLES:
    if name in chars:
        print(f"character 已存在：{name}")
        continue
    if name not in existing:
        print(f"SKIP {name}: preset 缺失")
        continue
    r = requests.post(BASE + "/lf/characters",
                      data=json.dumps({"name": name, "ref": name,
                                       "traits": [name]}).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, timeout=30)
    print(("OK " if r.ok else "FAIL ") + f"character {name}", r.status_code,
          r.text[:150])
print("DONE")