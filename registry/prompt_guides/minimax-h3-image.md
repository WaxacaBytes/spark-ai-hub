# MiniMax-H3-Image prompt guide: text-to-image and editing

Condensed from the instructions MiniMax ships with its prompt expander, MiniMax-H3-Image-PE
(`prompt/t2i/task_prompt.txt` and `prompt/edit/task_prompt.txt` in
https://huggingface.co/MiniMaxAI/MiniMax-H3-Image-PE), and from the example prompts in
https://huggingface.co/MiniMaxAI/MiniMax-H3-Image/tree/main/examples. The model was trained on
the expander's output, not on short prompts: MiniMax's own API rewrites every request into this
shape before generating. A one-line prompt works but loses most of the detail and instruction
following. Write it yourself, in English, as one paragraph.

## Text-to-image (generate_image)

One fluent English paragraph that describes the whole finished image. Keep text that should
appear in the picture in its own language, inside double quotes. For example:
`The title reads "你好".`

1. **Keep every hard fact from the request.** That includes exact text, names, counts, numbers,
   style, medium, and left/right/top/bottom order. Anything required must be *visible*: say what
   it is and where it sits.
2. **Photographs and scenes.** Cover subject identity, pose, contact, scale, environment,
   lighting (direction, warmth, shadows), lens or medium, and physical plausibility. For a body
   in motion, fix the scene layout first, then the camera, then state the body's orientation to
   the camera (front-facing, back-facing, left/right profile, three-quarter) and its frame
   direction (leftward, toward the camera...).
3. **Hands and contact.** Say which hand touches what and how. Use a waist-up framing when the
   hands or face matter.
4. **Posters, cards, UI, charts, infographics, packaging.** Lay the canvas out in reading order:
   header/title, subtitle, hero visual, panels, card rows, chart area, footer. Give each slot its
   position, its exact text, and what it shows. Never write "icons", "details" or "annotations"
   without saying what they are. Charts need a title, axis labels, ticks, units, a legend and
   values. Flowcharts need a few large numbered nodes and thick non-crossing arrows.
5. **Subject count.** Don't add main figures that weren't asked for. Background people should
   read as small silhouettes.
6. **Style comes after content.** Replace mood words with visible cues: not "cozy" but "warm
   light from the upper left casting long soft shadows across the bread".

Example: "rustic overhead farm-to-table feast" becomes
`The image is an overhead, top-down photograph of a rustic farm-to-table feast spread across a weathered, dark brown wooden table with visible grain, knots, and a worn finish. In the center, a large woven basket holds a freshly baked rustic loaf with a cracked golden-brown crust ... To the left, a large dark ceramic plate presents bright orange carrots, deep red heirloom tomatoes, purple cabbage ... The lighting is natural and warm, coming from the upper left and casting soft, long shadows to the lower right.`

## Editing (edit_image)

Pictures are numbered in the order you pass them: `<Picture 1>`, `<Picture 2>`, ... (up to 9).
Write the result, not the instruction: never "remove the hat", always "the target image shows
...". Write one paragraph in three parts, in this order:

1. **Name what you keep or reuse.** Use one sentence per element, each tied to its picture:
   `The man on the left in a dark sweater in <Picture 1> is <Subject 1>.`
   `The wooden desk sign reading 'MONEY TALKS' in <Picture 1> is <Subject 2>.`
   Copy readable text in the source exactly, in single quotes. Content that is new or removed
   gets no Subject number.
2. **One overview, then one clause per Subject:**
   `The target image shows <Subject 1> without his headphones, fist-bumping above <Subject 2>.`
   Then give each Subject its own sentence, using one of these four relationships:
   - `<Subject 2> is fully preserved.` Use this exact sentence and nothing more, and don't
     describe that Subject again.
   - `<Subject 1> is partially preserved; his identity, face and sweater remain, while his
     headphones are removed and he leans toward <Subject 3>.`
   - Attribute transfer: `<Subject 4> supplies the exact color transferred to <Subject 5>.`
   - Weak reference: `<Subject 6> serves as a loose palette reference for the new design.`
3. **Describe only what is new or changed,** and describe it richly: the new appearance, what
   fills a removed area, and how it fits the scene (scale, contact, perspective, shadows,
   reflections, lighting). Write any new or changed text in full, in single quotes. Don't
   re-describe preserved content.

For a grid or multi-panel layout, say "2 rows and 3 columns", never a bare "2x3".

Combine several changes into one edit rather than chaining edits.
