"""Split the sound into voice and the rest with Demucs (htdemucs). Run by dub.py in the Demucs environment.

Two passes: the second one takes out the faint voice the first leaves in its
background. The graphics card is used when enough of its memory is free.
"""

import json
import os
import sys

import torch
from demucs.separate import main

FREE_VIDEO_MEMORY = 4 * 1024 ** 3

with open(sys.argv[1], encoding="utf-8") as stream:
    job = json.load(stream)
torch.set_num_threads(job["threads"])
device = "cuda" if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] >= FREE_VIDEO_MEMORY else "cpu"


def separate(audio, out_dir):
    main(["-n", "htdemucs", "--repo", job["model"], "--two-stems", "vocals", "-d", device, "-j", "1",
          "-o", out_dir, audio])


separate(job["audio"], job["out_dir"])
track = os.path.splitext(os.path.basename(job["audio"]))[0]
separate(os.path.join(job["out_dir"], "htdemucs", track, "no_vocals.wav"), job["second_out_dir"])
