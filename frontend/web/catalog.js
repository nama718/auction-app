/* House catalogue: display-only notes for the lots the server runs by default
 * (server.py --items). The server only sends a name and a starting price, so
 * this file adds what a printed auction catalogue would: a category, one line
 * of detail, the house estimate and a photograph. Lots listed by auctioneers
 * simply show without these notes.
 *
 * Photographs are from Wikimedia Commons; see lots/CREDITS.md for licenses.
 * `focus` is the CSS object-position that keeps the subject in frame.
 */
"use strict";

const CATALOG = {
  "Leica M3 Double Stroke": {
    category: "Camera",
    detail: "1954 · 35 mm rangefinder · Double-stroke film advance",
    estimate: [6000, 9000],
    photo: { slug: "leica-m3", focus: "50% 55%", author: "Rama", license: "CC BY-SA 2.0 FR",
             page: "https://commons.wikimedia.org/wiki/File:Leica_M3_mg_3851.jpg" },
  },
  "Rolex Cosmograph Daytona Panda": {
    category: "Timepiece",
    detail: "Automatic chronograph · White panda dial · Ceramic bezel",
    estimate: [28000, 36000],
    photo: { slug: "rolex-daytona", focus: "50% 50%", author: "Shuntfield", license: "CC BY-SA 4.0",
             page: "https://commons.wikimedia.org/wiki/File:Rolex_Cosmograph_Daytona_Panda.jpg" },
  },
  "Apple-1 Computer (1976)": {
    category: "Computing",
    detail: "Hand-built in 1976 · One of about 200 ever made",
    estimate: [300000, 450000],
    photo: { slug: "apple-1", focus: "55% 50%", author: "The wub", license: "CC BY-SA 4.0",
             page: "https://commons.wikimedia.org/wiki/File:Apple-1,_1976,_Computer_History_Museum.jpg" },
  },
  "Porsche 911 GT3 RS": {
    category: "Automobile",
    detail: "992 generation · 4.0 L flat-six · 518 hp · Weissach package",
    estimate: [350000, 420000],
    photo: { slug: "porsche-911-gt3-rs", focus: "55% 60%", author: "Alexander Migl", license: "CC BY-SA 4.0",
             page: "https://commons.wikimedia.org/wiki/File:Porsche_992_GT3_RS_DSC_9055.jpg" },
  },
  "Lamborghini Countach LP400": {
    category: "Automobile",
    detail: "1976 · 3.9 L V12 · Periscopio roof",
    estimate: [800000, 1100000],
    photo: { slug: "lamborghini-countach", focus: "50% 60%", author: "Alexander Migl", license: "CC BY-SA 4.0",
             page: "https://commons.wikimedia.org/wiki/File:Lamborghini_Countach_LP400_Periscopio_(1976)_Auto_Zuerich_2021_IMG_0460.jpg" },
  },
  "McLaren Senna": {
    category: "Automobile",
    detail: "2019 · 4.0 L twin-turbo V8 · 789 hp · 1 of 500",
    estimate: [1200000, 1500000],
    photo: { slug: "mclaren-senna", focus: "45% 62%", author: "Alexander Migl", license: "CC BY-SA 4.0",
             page: "https://commons.wikimedia.org/wiki/File:McLaren_Senna_Genf_2018.jpg" },
  },
  "Ferrari F40": {
    category: "Automobile",
    detail: "1990 · 2.9 L twin-turbo V8 · 471 hp",
    estimate: [2200000, 2800000],
    photo: { slug: "ferrari-f40", focus: "50% 58%", author: "Alexander-93", license: "CC BY-SA 4.0",
             page: "https://commons.wikimedia.org/wiki/File:Ferrari_F40_GIMS_2024_1X7A2271.jpg" },
  },
  "Bugatti Chiron Super Sport": {
    category: "Hypercar",
    detail: "2021 · 8.0 L quad-turbo W16 · 1,578 hp",
    estimate: [3600000, 4200000],
    photo: { slug: "bugatti-chiron-super-sport", focus: "50% 58%", author: "Vauxford", license: "CC BY-SA 4.0",
             page: "https://commons.wikimedia.org/wiki/File:2021_Bugatti_Chiron_Super_Sport_8.0_Front.jpg" },
  },
};

const photoUrl = (photo, thumb = false) => `lots/${photo.slug}${thumb ? "-thumb" : ""}.webp`;
