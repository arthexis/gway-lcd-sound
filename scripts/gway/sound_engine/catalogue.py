"""Built-in earcon patterns and descriptions (no runtime or hardware dependencies)."""

PATTERNS = {
    "button": (
        (180, 0.055, 0.0),
    ),
    "button-long": (
        (180, 0.120, 0.0),
    ),
    "button-cancel": (
        (180, 0.035, 0.015),
        (180, 0.035, 0.0),
    ),
    "ok": (
        (1047, 0.075, 0.0),
    ),
    "notice": (
        (784, 0.055, 0.085),
        (784, 0.105, 0.0),
    ),
    "email": (
        (659, 0.055, 0.025),
        (880, 0.065, 0.025),
        (1175, 0.095, 0.0),
    ),
    "attention": (
        (523, 0.080, 0.050),
        (1047, 0.105, 0.0),
    ),
    "warning": (
        (1047, 0.080, 0.085),
        (523, 0.190, 0.0),
    ),
    "error": (
        (392, 0.085, 0.050),
        (392, 0.085, 0.050),
        (392, 0.110, 0.0),
    ),
    "noise": (
        (147, 0.4995, 0.0),
        (98, 0.1665, 0.0),
    ),
    "busy": (
        (659, 0.035, 0.035),
        (659, 0.035, 0.095),
        (659, 0.035, 0.035),
        (659, 0.055, 0.0),
    ),
    "critical": (
        (880, 0.090, 0.035),
        (440, 0.110, 0.035),
        (880, 0.090, 0.035),
        (440, 0.150, 0.0),
    ),
    "undervoltage": (
        (247, 0.120, 0.045),
        (196, 0.170, 0.045),
        (147, 0.240, 0.0),
    ),
}

DESCRIPTIONS = {
    "button": "short low button thump",
    "button-long": "extended low button thump",
    "button-cancel": "quick low double tap",
    "ok": "single high chirp",
    "notice": "two even mid chirps",
    "email": "quick rising mail triad",
    "attention": "rising low-high pair",
    "warning": "falling high-low pair",
    "error": "three low buzzes",
    "noise": "long grave buzz with deeper tail",
    "busy": "four fast ticks",
    "critical": "alternating alarm",
    "undervoltage": "low descending power sag",
}
