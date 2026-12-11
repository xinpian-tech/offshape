#let data = json("drawing_meta.json")

#set page(
  paper: data.at("paper", default: "a4"),
  flipped: true,
  margin: (x: 10mm, y: 10mm),
)
#set text(font: ("DejaVu Sans", "Liberation Sans", "Noto Sans"), size: 8.5pt, fill: rgb("#0f172a"))

#box(
  width: 100%,
  height: 100%,
  stroke: 1.2pt + rgb("#0f172a"),
  inset: 4mm,
)[
  #grid(
    columns: (1fr,),
    rows: (1fr, auto),
    row-gutter: 4mm,
    [
      #align(center + horizon)[
        #image("views.svg", width: 100%, height: 100%, fit: "contain")
      ]
    ],
    [
      #grid(
        columns: (1.5fr, 1fr),
        column-gutter: 4mm,
        [
          #table(
            columns: (auto, 1fr, auto, auto),
            stroke: 0.5pt + rgb("#475569"),
            inset: (x: 4pt, y: 3pt),
            fill: (_, y) => if y == 0 { rgb("#e2e8f0") } else { none },
            [*\#*], [*Part Name*], [*Envelope (mm)*], [*Volume (cm³)*],
            ..data.bom.enumerate().map(((i, row)) => (
              str(i + 1),
              row.name,
              row.envelope,
              row.volume_cm3,
            )).flatten()
          )
        ],
        [
          #table(
            columns: (auto, 1fr),
            stroke: 0.6pt + rgb("#0f172a"),
            inset: (x: 5pt, y: 3.5pt),
            [*TITLE*], [#strong(data.title)],
            [*UNITS*], [Millimeters (mm) — 3rd Angle Projection],
            [*ENVELOPE*], [#data.envelope],
            [*GENERATED*], [#data.generated_at],
            [*ENGINE*], [Offshape / OpenCASCADE B-Rep HLR],
          )
        ],
      )
    ],
  )
]
