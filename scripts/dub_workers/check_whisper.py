"""Write down what a listener hears in every take. Run by dub.py with the pipeline's own Python.

Half precision on the graphics card needs about 2 GB of video memory instead of 5.
"""

import json
import os
import sys

import torch
import torch.nn.functional as F
import whisper
import whisper.model

with open(sys.argv[1], encoding="utf-8") as stream:
    job = json.load(stream)
torch.set_num_threads(job["threads"])
name = job["model"]
if not os.path.isfile(name):
    url = whisper._MODELS.get(name)
    cache = os.path.join(os.getenv("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "whisper")
    if not url or not os.path.isfile(os.path.join(cache, os.path.basename(url))):
        sys.exit(f"the Whisper model {name} is not downloaded; see docs/guides/dub.md")
half = torch.cuda.is_available()
model = whisper.load_model(name, device="cpu")
if half:
    whisper.model.LayerNorm.forward = lambda self, x: F.layer_norm(
        x.float(), self.normalized_shape, self.weight.float(), self.bias.float(), self.eps
    ).type(x.dtype)
    model = model.half().to("cuda")
heard = {}


def save():
    with open(job["out"], "w", encoding="utf-8") as stream:
        json.dump(heard, stream, ensure_ascii=False)


for number, item in enumerate(job["items"], 1):
    result = model.transcribe(item["file"], language=job["language"], temperature=0, fp16=half,
                              condition_on_previous_text=False)
    heard[item["name"]] = result["text"].strip()
    if number % 20 == 0:
        save()
        print(f"checked {number}/{len(job['items'])}", flush=True)
save()
