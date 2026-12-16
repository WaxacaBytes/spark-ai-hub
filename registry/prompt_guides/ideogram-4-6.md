# Ideogram 4.6 prompt guide: plain text works, a JSON caption works better

Condensed from Ideogram's docs/prompting.md and its Magic Prompt system prompts
src/ideogram4/magic_prompt_system_prompts/text_to_image_v1.txt and image_to_image_v1.txt
(https://github.com/ideogram-oss/ideogram4.6, Apache-2.0). Ideogram 4.6 takes a plain sentence,
but follows layout, text, colours and edits more closely when the `prompt` is a structured caption.
There are two formats, one per tool: a **JSON caption** for generate_image (it describes the whole
picture) and an **instruction caption** for edit_image (it describes the edit). Send either as the
`prompt` string: one line of minified JSON, no code fences, no other text.

## 1. generate_image: the JSON caption

```
{"high_level_description":"...","style_description":{...},"compositional_deconstruction":{"background":"...","elements":[...]}}
```

- **high_level_description** (strongly recommended): one or two sentences that start with the
  subject: who or what, the medium, the overall composition. No "this image shows".
- **style_description** (optional). If present it needs `aesthetics`, `lighting`, `medium` and
  exactly one of `photo` / `art_style`, keys in this exact order:
  - photo: `aesthetics`, `lighting`, `photo`, `medium` ("photograph"), `color_palette`
  - anything else: `aesthetics`, `lighting`, `medium` ("illustration", "3d_render", "painting",
    "graphic_design", ...), `art_style`, `color_palette`
  `color_palette` is optional and always last: up to 16 uppercase `#RRGGBB` colours that steer
  the picture's dominant colours. Include the background colour, and both highlight and shadow.
- **compositional_deconstruction** (required): `background` first, then `elements`, both required.
- **background**: the setting only: sky, walls, floor, ground, distant scenery, light. Things a
  viewer could point at and place are elements.
- **elements**: one entry per subject, object or block of text, keys in this order:
  - `{"type":"obj","bbox":[y1,x1,y2,x2],"desc":"...","color_palette":[...]}`
  - `{"type":"text","bbox":[y1,x1,y2,x2],"text":"...","desc":"...","color_palette":[...]}`
  `bbox` and `color_palette` (up to 5 colours) are optional. `bbox` is `[y_min, x_min, y_max,
  x_max]`, 0-1000 on both axes, top-left origin, measured on the picture you ask for.
- **desc**: what it is, its colours, materials, pose, expression, in English. Name what the user
  named (a brand, character, landmark) by its name. Commit to one value: no "or", "such as".
- **Text**: every word a viewer could read is its own `text` element with `text` verbatim (keep
  the user's language and capitals); `desc` gives size, place, typeface category, weight, colour.
  Use `\n` for stacked lines of one block.
- Unknown keys, missing required keys or keys out of order make the server refuse the caption.

Example:

```
{"high_level_description":"A clean, modern business card layout for a tech company.","style_description":{"aesthetics":"minimal, professional, geometric","lighting":"even, diffuse studio lighting","medium":"graphic_design","art_style":"flat vector design, generous whitespace, sans-serif typography","color_palette":["#FFFFFF","#F0F0F0","#333333","#0066FF","#00CC88"]},"compositional_deconstruction":{"background":"A solid off-white card surface with subtle paper texture.","elements":[{"type":"text","text":"ACME TECH","desc":"Bold dark grey sans-serif company name across the upper third of the card."},{"type":"text","text":"hello@acme.tech","desc":"Small blue sans-serif contact email near the bottom of the card."}]}}
```

## 2. edit_image: the instruction caption

The reference images go in `images`, not in the prompt. The prompt names them by position:
"image 1", "image 2", in the order you pass them. One object with one key, `instruction_caption`,
holding five lists and a sentence, all required, in this order:

| Key | What it holds |
|---|---|
| `high_level_instruction` | One sentence: how the output relates to the reference images. |
| `content_change_instructions` | One entry per content change asked for. |
| `content_that_stay_the_same` | Content carried over unchanged from a reference. |
| `style_change_instructions` | Style changes asked for (lighting, colour, material, art style). May be `[]`. |
| `style_that_stay_the_same` | Style kept from a reference. May be `[]`. |

Every entry is `{"type":"...","desc":"..."}`. Types:

- Something from a reference, changed: `object_reference:object_modify`,
  `object_reference:object_move`, `character_reference:character_modify`,
  `character_reference:character_move`, `text_reference:text_modify`, `text_reference:text_move`.
- New or gone: `object_add`, `character_add`, `text_add`; `object_remove`, `character_remove`,
  `text_remove` (one reference only).
- Kept: `object_reference:object_same`, `character_reference:character_same`,
  `background_reference`, `style_reference`.
- Whole-picture edits: `background_variation`, `spot_change`, `inpainting`, `perspective_shift`,
  `color_palette`, `style_reference` (same style, different subjects), `layout_reference`,
  `background_removal`, `ui_change`, `aspect_ratio_changes`, `upscale`, `general_edits`.

Writing `desc`:

- **Name the image**: "the man from image 2, wearing a tweed jacket", never just "the man".
- **Only what was asked** goes in the change lists; everything else that must stay goes in
  `content_that_stay_the_same`.
- **Be concrete**: colour and material for what you add; position in words (top-left, center).
  Instruction captions have no boxes.
- **Quote text exactly**, in double quotation marks. **Name both ends of a style change**: "from
  brushed steel to pale oak".

Example (one reference image of a dog on a lawn):

```
{"instruction_caption":{"high_level_instruction":"The same golden retriever from image 1 on a sandy beach instead of the lawn","content_change_instructions":[{"type":"background_variation","desc":"Replace the green lawn behind the golden retriever from image 1 with a wide beach of pale sand, low blue-green surf across the top third of the frame, and a clear blue sky."}],"content_that_stay_the_same":[{"type":"character_reference:character_same","desc":"The golden retriever from image 1, sitting in the center of the frame, with its fluffy golden coat, red collar and open-mouthed expression."}],"style_change_instructions":[{"type":"color_palette","desc":"From the cool green shade of image 1 to warm, bright midday sunlight."}],"style_that_stay_the_same":[{"type":"style_reference","desc":"The shallow depth-of-field photographic look of image 1."}]}}
```

## 3. Sizes and references

- Output sides are multiples of 16, each 256 or more, at most 4096x4096 pixels in total, aspect
  ratios up to 6:1. An edit keeps the first reference image's shape unless you ask for one.
- Each reference is resized to multiples of 32 pixels; all references for one edit share a budget
  of 20480 tiles of 32x32 pixels (about twenty 1-megapixel pictures).
- Pixels the edit did not change are restored from image 1 (snapback), so untouched areas stay
  exact.
