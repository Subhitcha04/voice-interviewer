# Using a real photo for the interviewer

Drop two files in this folder and reload; nothing else changes:

* `portrait.jpg`: a square (1:1), front-facing head-and-shoulders photo, neutral expression, mouth closed, eyes open, plain background.
  **Use only a photo you have the right to use** (your own, a model-released or licensed stock image). Do not use a real person's
  photo without their written permission, and do not use a photo of a public figure.
* `portrait.json` (optional): positions as percentages of the image. Defaults are for a centred portrait; adjust until the
  eyelids sit over the eyes and the dark mouth shape sits on the lips:

```json
{ "eyeL": {"x": 36, "y": 38, "w": 11, "h": 5.5}, "eyeR": {"x": 53, "y": 38, "w": 11, "h": 5.5},
  "mouth": {"x": 50, "y": 63, "w": 15, "h": 7}, "skin": "#d4a283", "pivot": {"x": 50, "y": 92} }
```
`skin` is the eyelid colour: sample it from the photo's upper eyelid. `pivot` is where the head hinges when it nods (the neck).

This is a 2-D photo rig: the head nods and tilts, the eyes blink, the mouth opens with the audio level. It is not a 3-D face and
cannot change expression, so a photoreal result depends on the photo. If it does not look right, remove `portrait.jpg` to return to the illustration.
