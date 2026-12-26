# STATUS — how usable each part is

The percentage in the [README](../README.md) is the number of checks a part has passed,
20 % each. It is counted, not estimated, and it measures proof, not quality: 60 % does
not mean that the result is 60 % good.

| Check | Passed when |
|:---|:---|
| Tests | automated tests cover it |
| Accepted | the owner checked its result on real footage and accepted it |
| Published | its result is in a published clip |
| No known fault | it is accepted and no open issue describes a fault or a hand fix from a real clip |
| Elsewhere | someone else, or a clean computer, used it from the install guide alone |

When records disagree or say nothing, the answer is no.

| Part | Tests | Accepted | Published | No known fault | Elsewhere | Usable |
|:---|:---:|:---:|:---:|:---:|:---:|---:|
| Subtitles and translation | yes | yes | yes | yes | no | 80 % |
| Talking-head cut | yes | yes | yes | no (#131, #140) | no | 60 % |
| Finishing in FilmCraft | yes | yes | yes | no (#168, #169) | no | 60 % |
| Titles, description, publish kit | yes | yes | yes | no (#142) | no | 60 % |
| Thumbnail | yes | yes | yes | no (#75) | no | 60 % |
| Shorts | yes | yes | yes | no (#196) | no | 60 % |
| Private upload to YouTube | yes | yes | no | yes | no | 60 % |
| Voice track in another language | yes | yes | yes | yes | no | 80 % |
| Background removal | yes | no | no | no | no | 20 % |
| B-roll search in your own footage | no | no | no | no | no | 0 % |
| Holiday director (frozen) | yes | no | no | no | no | 20 % |
| Web app (frozen) | yes | yes | no | no | no | 40 % |

Sources, 2026-12-26: [the December audit](reports/AUDIT-2026-12.md), [`RELEASES.md`](RELEASES.md),
#186 (upload), #147 and the owner (voice track, on a public clip), the open issues. The director's row is about the
version since v0.3.0, which the owner has not checked on a real clip. *Elsewhere* waits
for the clean-install test (#121).

A change here changes the README table in the same commit; `tests/test_readme_layout.py`
compares them.
