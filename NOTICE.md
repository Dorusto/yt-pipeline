# NOTICE

yt-pipeline is licensed under AGPL-3.0-or-later (see [`LICENSE`](LICENSE)). This
file lists the third-party credits and the required notices. The complete table
of every dependency and its licence is in [`docs/licences.md`](docs/licences.md).

## Montserrat

Copyright 2024 The Montserrat.Git Project Authors (https://github.com/JulietaUla/Montserrat.git)

Licensed under the SIL Open Font License, Version 1.1. The full licence text is
in [`assets/fonts/OFL-Montserrat.txt`](assets/fonts/OFL-Montserrat.txt).

## JetBrains Mono

Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)

Licensed under the SIL Open Font License, Version 1.1. The full licence text is
in [`assets/fonts/OFL-JetBrainsMono.txt`](assets/fonts/OFL-JetBrainsMono.txt).

## FilmCraft

FilmCraft (`filmcraft-cli`) is licensed under MIT OR Apache-2.0. Keep its notice
when redistributing it.

## RobustVideoMatting

RobustVideoMatting (RVM) is licensed under GPL-3.0. It is fetched at first run
through `torch.hub` and is never vendored into this repository.

## ffmpeg / ffprobe

ffmpeg and ffprobe are licensed under LGPL-2.1-or-later or GPL-2.0-or-later,
depending on the build. They are called as a separate program, not linked.

## OpenCV

OpenCV (`opencv-python-headless`) is licensed under Apache-2.0.

## YuNet

The YuNet face detection model (OpenCV Zoo) is licensed under the MIT License,
Copyright (c) 2020 Shiqi Yu. The full licence text is in the model's
[LICENSE](https://github.com/opencv/opencv_zoo/blob/main/models/face_detection_yunet/LICENSE).

## MobileNetV2

The MobileNetV2 ONNX model (ONNX model zoo) is licensed under Apache-2.0, as its
[model README](https://github.com/onnx/models/blob/main/validated/vision/classification/mobilenet/README.md)
states.

## Qwen3-TTS, Chatterbox and Demucs

Used by `scripts/dub.py`; none of their code or weights is in this repository,
the user installs them (`docs/guides/dub.md`). Qwen3-TTS (Alibaba Qwen team) is
licensed under Apache-2.0. Chatterbox (Resemble AI) is licensed under MIT and
adds an inaudible watermark to the audio it generates. Demucs (Meta) is licensed
under MIT.

## RNNoise

RNNoise is licensed under BSD-3-Clause. The noise-reduction model `arnndn.rnnn`
(GregorR/rnnoise-models) is not subject to copyright: its
[README](https://github.com/GregorR/rnnoise-models) says "none of this work is
creative and thus none of it is subject to copyright".

## HyperFrames

HyperFrames is licensed under Apache-2.0.

## youtubeuploader

youtubeuploader (https://github.com/porjo/youtubeuploader) is licensed under
Apache-2.0. It is called as a separate program and is not bundled.

## Complete list

See [`docs/licences.md`](docs/licences.md) for every dependency, its licence and
how it is used.
