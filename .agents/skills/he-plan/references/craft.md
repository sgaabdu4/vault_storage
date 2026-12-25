# Craft checklist

Load for the `Craft` rule in [ux.md](ux.md) and for `look --critique`. A tell is a sign that a template, not a person, made the screen. Each numbered line gives the tell, then the fix after the arrow, then its source tag in round brackets (such as A75 or emil), then one owner in square brackets. Sources: Slop Patterns codes (sloppatterns.com, MIT) and `emil` (emilkowalski/skills, MIT). Owner `[code: <rule>]` = the `browser measure` rule of that name finds the tell, so a reviewer skips the line. Owner `[final]` means taste that code cannot measure. The final pass judges that taste once: the single `look` run on the finished screens before the PR, whose reviewer gets the ux.md Craft rule but not this file. `look --critique` judges the `[final]` lines while a new design takes shape. When a note before the arrow names a measure rule, that rule reports only the case in the note; judge the rest of the tell. A Craft Fail names `Craft line N`, the element and the fix.

## Tells

1. A repeated part, such as a row or card, whose boxes (tiles, chips, pills, selected fills) use more than 3 corner radii → one radius per level (A75). [code: radius-mix]
2. A nested corner larger than the outer radius minus the inset → an inner radius no larger than the outer radius minus the inset (A75). [code: nested-radius]
3. A card inside a card, or a ghost card (a hairline border plus a big shadow) → one level of containment and one edge, a border or a shadow; group with space, not boxes (A24, A65). [final]
4. The same gap inside a group as between groups, so the groups do not stand apart → tighter inside a group, wider between groups (A38, A85). [final]
5. A leading tile or avatar that leaves dead space under it, beside several lines of text → a smaller tile aligned to the first line, or a tile aligned to the text block (A39). [final]
6. A large filled or pill control on a small meta line → quiet text or icon button with a 44 px hit area, or move it to the row end (B122). [final]
7. Badges compete, or controls with different roles look alike: many badges or pills, dark badges beside light pills, a status tag in the primary button's fill, or tabs, a filter and an action button drawn the same way (code cannot read roles) → badge only a state the user must notice; give the tabs, one compact filter and a plain action button different looks (A93). [final]
8. Big empty areas beside cramped parts, such as a cut side-rail label (the `cut-label` rule reports that cut label) → give the cramped part the room; shrink the empty area (A39, A113). [final]
9. Nine or more font sizes on one screen → five sizes far apart; use weight or spacing for any other emphasis (A122). [code: type-scale]
10. A loading skeleton shaped unlike the loaded content, or an empty state with no next step → mirror the final layout; say what to do next (A202, B39). [final]
11. Repeated parts (rows, headers, table columns, buttons) drawn in different styles, or numbers left-aligned in a column (the `part-drift` rule reports parts whose spacing drifts; `column-edge` and `list-header-edge` report table cells and list headers off their column) → one shared part, one edge; right-align numbers (A284, A208). [final]
12. A thick coloured stripe on one side of a rounded card → one full border, or none (A60). [code: corner-stripe]
13. Two stacked facts in one cell with the same size, weight and colour → one step of size, weight or colour between them (A59). [code: same-style-facts]
14. AI-look defaults the project did not choose: Inter-style sans, purple gradients, glowing buttons, a serif headline with one italic word, four stat cards in a row → take font, colour and shape from `DESIGN.md` (A1, A2, A9, A20, A31). [final]

## Motion

Judge motion from the code or the plan, never from a still picture. `look --critique` sees only pictures, so it skips this section. Exception to line 15: a movement listed in `approved-motion` of `DESIGN.md` may last up to its listed time, and may repeat without end only when marked `endless`. The project owner approves each value; never add one to silence a finding.

15. A UI transition over 500 ms → 150 to 250 ms for most transitions, and up to 500 ms only for modals and drawers (emil). [code: motion-limits]
16. `transition: all`, or a transition or keyframe animation of a layout property (width, height, top, left, right, bottom, margin, padding, or a min- or max- size) → name each property; animate `transform` and `opacity` (emil). [code: motion-limits]
17. An `ease-in` transition on an overlay that enters or leaves (a dialog, menu, tooltip, alert, status or popover) or on a fixed element → a strong `ease-out`, not the stock `ease` (emil). [code: motion-limits]
18. Motion on a keyboard action or one used 100+ times a day → none (emil). [final]
19. Hover motion outside `@media (hover: hover)`, or an element that still moves under `prefers-reduced-motion` (the `motion-guard` rule reports a moving page with no `prefers-reduced-motion` rule at all) → put hover motion inside `@media (hover: hover)`; under reduced motion, keep only opacity fades (emil). [final]
20. An open modal dialog or popover, or a fixed or absolutely placed dialog, menu, tooltip or toast, that appears with no opacity or transform motion → a short fade or scale in, such as an `@starting-style` opacity transition; an alert, and any overlay under reduced motion, may appear at once (emil). [code: enter-motion]
