"""How close each take sounds to the reference voice, on the CPU, with Chatterbox's voice encoder."""

import json
import os
import sys

import librosa
import numpy as np
import torch
from chatterbox.models.voice_encoder import VoiceEncoder
from safetensors.torch import load_file

with open(sys.argv[1], encoding="utf-8") as stream:
    job = json.load(stream)
torch.set_num_threads(job["threads"])
encoder = VoiceEncoder()
encoder.load_state_dict(load_file(os.path.join(job["model"], "ve.safetensors")))
encoder.eval()


def embed(path):
    wave, _ = librosa.load(path, sr=16000)
    return encoder.embeds_from_wavs([wave], sample_rate=16000).mean(0)


reference = embed(job["voice"])
scores = {}
for item in job["items"]:
    other = embed(item["file"])
    scores[item["name"]] = round(float(np.dot(reference, other) / np.linalg.norm(reference)
                                       / np.linalg.norm(other)), 3)
with open(job["out"], "w", encoding="utf-8") as stream:
    json.dump(scores, stream)
