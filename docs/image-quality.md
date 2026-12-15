# Image quality of DX/CR exposures

What it is for: dose figures cannot tell whether a low-dose exposure was still diagnostic, or
whether the device compensated with more dose and still gave a poor image. This scores each
exposure's **processed (for-presentation) image**, the one the radiologist reads, against the
same device's images of the same exam, and says what could be done better. It is **not a
diagnosis and not validated against readers yet** (see [Anchoring](#anchoring-to-readers)).

Code: `dozimetrix/imagequality/`. Tables: `iq_request`, `image_quality`, `image_grade`; the
switch `device.image_quality`.

## How images arrive

- **Devices page → Image quality: score.** Every new DX/CR study of the device is queued at
  import (`iq_request`, source `ingest`).
  - A device whose doses come from **image headers** (no dose report, e.g. the GE Discovery
    XR656): the sync already receives every image in full. The import keeps it in
    `data_dir/imagecache/<study>/<sop>.dcm` instead of deleting it: **no extra PACS load**.
  - A device that sends a **dose report** (RDSR: the Siemens rooms): its images are not part of
    the sync. They are **fetched from the PACS** for every study (C-GET, full size): real load
    on the PACS, which the admin accepts by ticking the box.
- **Study page → Image quality panel → Evaluate** (admin, audit-logged): scores one study now, from the
  cache or fetched.
- **Backfill:** `dozimetrix iq --device ID --day YYYY-MM-DD [--limit N]` fetches and scores a day.
- The cache keeps each image **24 hours** (by file time; the live receiver prunes hourly), with
  its preview PNG. Folders 0700, files 0600: they are patient data. About 4-6 MB per image on
  the Discovery (uncompressed, 14 bit).

The scorer is `dozimetrix iq --pending`, a **separate process** with its own lock
(`data_dir/iq.lock`), niced. The live receiver starts it when studies wait (an import-queued
study waits 2 minutes for the rest of its images); the button starts it at once. It never runs
in the import, which stays serialised and fast. Without numpy (`pip install
'dozimetrix[imagequality]'`) the image is marked `failed: not installed`.

Only CR and DX **for presentation**, **ORIGINAL** images are scored: not for-processing copies,
not derived images or secondary captures. An image is matched to its exposure by SOP Instance
UID (header exposures), else Irradiation Event UID, else acquisition time (10 s) and kV.

## Exposure indicator

`indicator.py`, header only:

- **IEC 62494-1** when present: DI (0018,1413), or 10·log10(EI/EI_T).
- **GE DEI** otherwise. It is in the private group `GEMS_GDXE_FALCON_04`, found by `dozimetrix
  iq-probe` on the Discovery in 2026-12:

  | Element | Content |
  |---|---|
  | (0011,1033) | Detected Exposure Index |
  | (0011,1037) | the protocol's DEI lower/upper limits |
  | (0011,1034/1035) | compensated/uncompensated detector exposure, µGy |
  | (0011,1036) | median anatomy count |
  | (0011,1012) | the console's patient size class |
  | (0011,1031/1032) | detected/adjusted field of view |

  The limits are **not centred on 1**: hand 0.41-1.24, lateral C-spine 0.20-0.61. So the target
  is taken as their geometric centre: DI ≈ 10·log10(DEI / √(lower·upper)), with the limits at
  ±half their span (±2.4 dB). This is an approximation, labelled "GE" wherever it is shown.
  Protocols with limits -1/-1 (long-length imaging, COLOANA_PASTING) have no target, so they get
  no DI; the DEI is kept.
- **How far the GE DEI can be trusted** (a day of the Discovery, 380 images):
  - It follows GE's own detector exposure closely (r 0.90-0.99 in every protocol).
  - In knee, forearm, neck and long leg, the measured noise falls with it at the rate √dose
    predicts (about -0.05 decades per dB). This checks both the DEI and the noise measure.
  - **Feet and hands are different.** At one fixed technique (54 kV, 2.6 mAs, 30 feet), the DI
    spread from -6.6 to +2.2: an 8x exposure range with no physical cause. Noise rose with
    DI instead of falling. The "repeat" feet were weight-bearing exams: two feet with the
    shins, or a lateral on the platform. What GE's region measures changes; the dose does not.
  - So a GE DI out of its band counts only when the image's noise agrees: under/repeat needs
    the noise above the exam's (z ≥ 1, or above the noise-for-mAs line); over/excessive needs it
    not above the median. Otherwise it is shown as "not borne out by the noise", with a
    "check the index region" note. Before the baseline exists it cannot be checked: GE's advice
    is kept one severity lower and says so. An IEC DI (Siemens rooms) is used as it is.
- RelativeXRayExposure (0018,1405), which the import stored as the vendor EI, is GE's "Image
  Dose" × 1000, **not** the DEI.
- **Actions** (AAPM TG-116, 2009): above +3 excessive; above the upper limit (+1, or the
  vendor's) over; below the lower limit (-1, or the vendor's) under; below -3 repeat. The
  limits are site limits in the TG-232 (2018) sense.

The GE values are also kept with each header exposure at import (`event.extra_json.ge`), so
they are available for every Discovery exposure, scored or not.

## Measurements

`metrics.py`, numpy only. Everything is measured on the image **as displayed**: the modality
LUT, the first VOI (window or LUT), MONOCHROME1/INVERSE turned so that bright means
attenuating, scaled 0..1. The processing is part of what is judged, so it is not undone.

| Measure | Method | Reference |
|---|---|---|
| Field | the image minus constant borders and the DICOM rectangular shutter | — |
| Anatomy | below the valley after the histogram's lowest peak, if that peak is dark, flat and 3-90 % of the field (direct exposure); else the whole field. A constant mid-grey (a rotated image's padded corners) is not anatomy | — |
| Noise | Immerkær's estimate per 64-px tile inside the anatomy, away from the skin line, no clipped pixel. Reported as the **median of the mid-grey tiles** (display 0.3-0.7). The display curve shapes it: on a knee, 0.004 in dark soft tissue and 0.014 at mid-grey. The whole curve by level is stored | Immerkær, CVIU 1996;64:300 |
| Noise cross-check | median \|finest diagonal Haar coefficient\| / 0.6745 (structure included) | Donoho & Johnstone, Biometrika 1994;81:425 |
| Clipping | anatomy at the detector's stored-value limit (burned out); anatomy at display black/white (lost to the window), counted at least 2 mm inside the outline (the mask's edge holds black air) | TG-116: repeat an over-exposure only if clipped |
| Sharpness | 10-90 % rise distance in mm across the 0.5 % strongest edges inside the anatomy: not within a profile's length + 2 mm of the anatomy outline (skin line), nor beside window-clipped pixels (side markers, burned-in text). The ratio between edge directions flags motion. With an overshoot above 100 % of the step, or a width under one pixel, the width is the processing's: shown as not measurable, and the image left out of the sharpness baseline | Marziliano et al., ICIP 2002 |
| Halo | overshoot beyond the two plateaus / step height, at the same edges | heuristic; no published threshold |
| Contrast | two classes of the anatomy (Otsu): difference / noise (CNR); the display range used (p2-p98) | — |
| Framing | the field beyond the anatomy + 1 cm (empty exposed area); anatomy at the field border per side; anatomy centre against field centre | — |
| Cut-off (hand, finger, thumb, foot, forefoot, toe) | the limb enters the field from one side; anatomy along 30-95 % of two sides or more is cut off (a side covered end to end is a ruler or positioning aid; no check without a background): an "act" suggestion, and framing capped at 10. Knee, elbow, wrist and long bones cross two sides by design and are not checked | heuristic |
| Chest only (exam XR-CHEST, XR-CHESTBED) | the noise at lung level as well (tiles of display 0.05-0.3), the CNR read as lung/soft tissue, and the field below the lung bases: the anatomy's dark (Otsu) class in the central half of each row (flank soft tissue and a child's bowel gas lie outside it), followed down from the row with the most until under 5 %; a base in the upper half of the field (a broad heart shadow hiding the lungs) is reported as not found. More than 5 cm suggests collimating at the bottom (heuristic, uncalibrated; it finds about the costophrenic angles) | — |

On the Discovery: about 0.3-0.6 s and 150 MB per image.

## Score

`score.py`.

- **Baseline**: the scored images of the same physical device, exam code (else anatomy),
  projection (else view) and size band. The size band is the one the protocol states, else the
  patient's band of the exam's type (ICRP 135: head exams by age, the rest by weight; a band of
  the other type is never used, so whether a weight was recorded does not move an image), else
  GE's size class. A band gets one label whatever its source (`kg50-80`, `mo132-180`).
  `dozimetrix iq --relevel` computes every image's keys again before scoring. When that group has fewer than 20 images, the same
  group without the size band is used.
- **Sub-scores** (0-100) for noise, sharpness, contrast, processing (halo) and framing.
  - Each measure is read as a robust z against the baseline: (value − median) / max(1.4826·MAD,
    10 % of the median).
  - 100 up to z = 1, falling to 0 at z = 4. A typical image scores 100; only an image clearly
    outside the usual spread is marked down. Plain percentile ranks were tried first: they
    marked down the tail of even a uniform group.
- **Exposure** is absolute:
  - the DI's TG-116 action (target 100, over 75, under 55, excessive 35, repeat 10). The
    bands are TG-116's; the points are our own weights, used only to make the level. The
    study page shows the DI and its band, never these points;
  - detector clipping;
  - without any DI, the noise residual: how much noisier the image is than its baseline's
    log(noise)-log(mAs) line predicts. This catches under-exposure that the processing hid.
- Window clipping above 5 % of the anatomy caps contrast at 50 (above 15 %: 25).
- **Processing** (halo) is shown but is **not part of the level**. On the Discovery, GE's
  edge-enhancement gains (`GEMS_FALCON_03`, the multi-frequency coefficients) are constant
  within each protocol. So a halo that differs within an exam comes from the anatomy (skin line,
  bone edges), not from a choice made for that exposure. Halo belongs in a per-protocol
  finding (the room report), not in a per-image suggestion.
- **Overall** = (mean + minimum) / 2 of the sub-scores present (processing excluded).
- **Levels**: Excellent ≥ 85, Good ≥ 70, Acceptable ≥ 50, Limited ≥ 30, else Poor.
- No level until the baseline holds 20 images ("baseline n/20").
  - `dozimetrix iq --relevel` re-scores from the stored measurements, without pixels.
  - Each scorer run re-levels the images that had none.
- **Suggestions** come from rules on the sub-scores and the technique (kV, mAs, time, DI):
  raise mAs, reduce mAs (with how much too much, from the DI), lower kV, check the processing,
  burned out, excessive contrast, motion/shorter time, collimate tighter, centre the beam,
  and check the GE index region.

## Study page

- An IQ column in the exposures table.
- An Image quality panel per image: level, sub-score bars, suggestions, measurements, and the
  preview while cached.
  - Preview colours: green field, cyan anatomy, yellow noise tiles, magenta edges, red clipped.
    At most 400 noise tiles are drawn: an even sample of those used, so they show where the
    median came from.
  - The preview is shown only to the pid, reader and admin roles: an image may carry burned-in
    identifiers.
  - Readers' grades per image (blind and study-page apart), the reader's own, and a Grade button.
- The page updates itself when the scoring ends (the live study stamp includes it).

## Grading by readers (`grading.html`, `imagequality/grading.py`)

Until grades anchor them, levels are relative: "worse than this device's usual images of this
exam". The `reader` role grades images on the page **Image grading** (account menu):

- **Scale**, one overall judgement of diagnostic quality for the exam's question: 5 excellent,
  4 good, 3 acceptable (diagnostic, with a defect), 2 limited (some questions only), 1 not
  diagnostic (repeat). **0 not gradeable** (a test or phantom shot, the wrong image) takes the
  image out of every baseline from the next relevel on, and out of the means; grading it again
  undoes that.
- **Defects** ticked with the grade: noise, under-/over-exposed, motion, positioning, cut-off,
  collimation, artefact, processing.
- **Blind queue** (`source: queue`): the image with its room, exam, protocol, projection and size
  band, nothing of the automatic result; drawn level by level (a level at random among those
  present, then an image of it), so rare poor images come up about as often as the common good
  ones and the order gives nothing away. Only these grades will calibrate the levels.
- **Study page** (`source: study`): the Grade button opens the same viewer for one image, with
  everything in view; kept apart.
- One grade per reader, image and source (grading again replaces it); the time to grade is kept.
- **Viewer**: full resolution, the image as the console sent it (modality LUT, its first window,
  16-bit), with zoom, pan and window/level. Keys 1-5 / 0, Enter saves, S skips, F fit, A 1:1,
  W window reset. On a phone or tablet: pinch zooms (and pans with the fingers), one finger pans,
  hold still then drag (or the W/L button) sets the window, double tap fits.
- **Privacy**: the full image goes to the reader, pid and admin roles; each opening is audited
  (`iq.image`), each grade too (`iq.grade`). An image opened by a reader is held in the cache 14
  days (`<sop>.hold`; `[image_quality] hold_days`) instead of a day, so it can be graded later or
  by a second reader.

### Anchoring the levels (to build once there are grades)

- A radiologist grades a sample blind, on a 5-point visual grading scale with the EUR 16261
  paediatric criteria.
- The level thresholds are then fitted to the grades (visual grading characteristics, Båth &
  Månsson, BJR 2007;80:169).
- Only then does "Poor" mean "not diagnostic", and the dose-quality curve answers "how much
  dose reduction is too much".
- Planned: a calibration view (about 50 blind grades per exam group): agreement of the automatic
  level with the grades, readers' agreement, proposed level cut-offs and sub-score weights. The
  proposal is applied only when an admin accepts it (it re-levels every image); the baselines
  themselves keep updating automatically.

## First backfill: Discovery, 2026-12-10

`dozimetrix iq --device 2 --day 2026-12-10` ran on a copy of the day (148 studies, 408 exposures).

- **Yield**
  - Every study and all 380 eligible images were scored, with no failures. Each one matched its
    exposure.
  - 288 images (76 %) got a level. The other 92 belong to exams with fewer than 20 images that
    day (ankle, humerus, pelvis ...). Production needs one to two weeks of images, or a longer
    backfill, before every common exam has a level.
- **Cost**
  - Fetching from the PACS: 19 min for the day, about 3 s per image, PACS-bound (16 % CPU).
  - Scoring again from the cache: 0.65 s per image. Peak memory was 530 MB, above the 300 MB
    aimed at.
  - The cache holds about 4.2 MB per image: 1.6 GB for a day of this room.
- **Levels**, of the 288 levelled images:
  - Excellent 143, Good 35, Acceptable 52, Limited 47, Poor 11.
  - Levels are relative, so about a fifth of an exam's images rating Limited or Poor is by
    construction, not a finding.
- **Suggestions** were made for 172 images in 103 studies. The most frequent:
  - collimate tighter: 45
  - reduce mAs: 49, of which 22 were "excessive" (DI > +3). HUMERUS ran at about 5x GE's target,
    and a sacrum at 12x.
  - check the GE index region: 32
  - blur: 24
  - "grainy at target DI": 14
  - under-exposed: 18
- **Found while doing it, and fixed**
  - A baseline-membership bug: an image that fell back to the exam's coarse baseline left its
    own, so the baselines never grew past 20.
  - The GE -1/-1 limits.
  - The GE DEI on feet and hands (above).
  - The processing sub-score (above).
- **Open**
  - One weak sub-score sets the level: (mean + min)/2 makes an image Limited for collimation
    alone, however good its noise, sharpness and exposure. Framing is a dose and practice
    finding rather than an image-quality one. Whether it should weigh less is for the readers'
    grades to decide.

## Not done yet, and what is unverified

- **Chest-specific criteria** for the mobile ICU rooms:
  - lung fields, rotation (clavicles against the spinous processes), inspiration, inclusion;
  - EUR 16260/16261; Lin, Samei et al., Med Phys 2012;39:7019 and 2014;41:111918;
  - von Berg et al., SPIE 2020 and 2024.
- A per-room report: the level distribution, and dose against quality (low dose/poor = too far,
  high dose/poor = over-compensation).
- **Unverified:**
  - Every threshold is a first choice: the z scale, the levels, the 5 % clipping, the 1 cm
    margin.
  - The motion ratio of 1.8 is uncalibrated, and anatomy alone makes edge directions differ.
  - The GE DEI centre-as-target reading, and the noise-agreement rule for it.
  - Peak memory per image (530 MB seen) should come down: the full-resolution float arrays.

## References

- Immerkær J. Fast noise variance estimation. CVIU 1996;64:300-302.
- Donoho DL, Johnstone IM. Ideal spatial adaptation by wavelet shrinkage. Biometrika 1994;81:425.
- Marziliano P et al. A no-reference perceptual blur metric. ICIP 2002.
- Narvekar ND, Karam LJ. A no-reference image blur metric based on the cumulative probability of
  blur detection (CPBD). IEEE TIP 2011;20:2678.
- AAPM TG-116 (Shepard et al.), An exposure indicator for digital radiography, 2009.
- AAPM TG-232 (Dave et al.), Med Phys 2018;45:e1146.
- IEC 62494-1:2008, Exposure index of digital X-ray imaging systems.
- Lin Y, Samei E et al. Med Phys 2012;39:7019; Samei E et al. Med Phys 2014;41:111918.
- European guidelines on quality criteria for diagnostic radiographic images, EUR 16260 (1996);
  in paediatrics, EUR 16261 (1996).
- Båth M, Månsson LG. Visual grading characteristics (VGC) analysis. BJR 2007;80:169.
- Uffmann M, Schaefer-Prokop C. Digital radiography: the balance between image quality and
  required radiation dose. Eur J Radiol 2009;72:202.
