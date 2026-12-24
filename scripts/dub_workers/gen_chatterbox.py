"""Takes with Chatterbox (English), cfg 0.5 and 0.3 in turn. Run by dub.py in the engine's environment."""

import json
import os
import sys

import soundfile as sf
import torch
from chatterbox.tts import ChatterboxTTS

with open(sys.argv[1], encoding="utf-8") as stream:
    job = json.load(stream)
torch.set_num_threads(job["threads"])
model = ChatterboxTTS.from_local(job["model"], device="cuda")
model.prepare_conditionals(job["voice"], exaggeration=0.5)
for number, item in enumerate(job["items"], 1):
    torch.manual_seed(item["seed"])
    audio = model.generate(item["text"], exaggeration=0.5, cfg_weight=(0.5, 0.3)[item["take"] % 2])
    sf.write(item["out"] + ".part", audio.squeeze(0).cpu().numpy(), model.sr, format="WAV")
    os.replace(item["out"] + ".part", item["out"])
    print(f"take {number}/{len(job['items'])}", flush=True)
