"""Takes with Qwen3-TTS, x-vector voice clone. Run by dub.py in the engine's environment."""

import json
import os
import sys

import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel

with open(sys.argv[1], encoding="utf-8") as stream:
    job = json.load(stream)
torch.set_num_threads(job["threads"])
model = Qwen3TTSModel.from_pretrained(job["model"], device_map="cuda:0", dtype=torch.bfloat16,
                                      attn_implementation="sdpa")
prompt = model.create_voice_clone_prompt(ref_audio=job["voice"], x_vector_only_mode=True)
for number, item in enumerate(job["items"], 1):
    torch.manual_seed(item["seed"])
    audio, rate = model.generate_voice_clone(text=item["text"], language=job["language_name"],
                                             voice_clone_prompt=prompt, max_new_tokens=item["max_tokens"])
    sf.write(item["out"] + ".part", audio[0], rate, format="WAV")
    os.replace(item["out"] + ".part", item["out"])
    print(f"take {number}/{len(job['items'])}", flush=True)
