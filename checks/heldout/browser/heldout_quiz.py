"""The held-out quiz: practice first, then a naturally negative normal question, then lognormal.

The lognormal question's Scale is a factor: 10 is the ratio of the ends of the 68% range (about
f squared) of a player who knows the answer to within a factor of 3, who then earns about 75.
"""

SLUG = "heldoutflow"

PRACTICE, NORMAL_Q, LOGNORMAL_Q = 0, 1, 2

TEXT = """\
Question: Warm-up: how many bones does an adult human have?
Answer: 206
Unit: bones
Scale: 30
Practice: yes
Factoid: Babies start with about 270; many fuse later.

Question: What is the average January temperature in Yakutsk, in degrees Celsius?
Answer: -38.6
Unit: °C
Scale: 8
Factoid: Yakutsk is built on continuous permafrost.

Question: How many transistors are on the Apple M1 chip?
Answer: 16000000000
Unit: transistors
Scale: 10
Distribution: lognormal
Factoid: It was the first Mac chip Apple designed itself.
"""

SCORING = {  # question: (distribution, answer, Scale), as in TEXT, for independent points
    PRACTICE: ("normal", 206, 30),
    NORMAL_Q: ("normal", -38.6, 8),
    LOGNORMAL_Q: ("lognormal", 16_000_000_000, 10),
}

QUESTION_TEXT = {
    PRACTICE: "adult human",
    NORMAL_Q: "Yakutsk",
    LOGNORMAL_Q: "Apple M1",
}
MODE_INDEX = {"normal": NORMAL_Q, "lognormal": LOGNORMAL_Q}

# Other players, so the crowd charts have a crowd. (nickname, {question: (mu, sigma)})
BOTS = [
    (
        "Bot Ada",
        {PRACTICE: ("200", "20"), NORMAL_Q: ("-30", "8"), LOGNORMAL_Q: ("9000000000", "3")},
    ),
    (
        "Bot Bo",
        {PRACTICE: ("250", "40"), NORMAL_Q: ("-42", "5"), LOGNORMAL_Q: ("20000000000", "2")},
    ),
    (
        "Bot Cy",
        {PRACTICE: ("180", "30"), NORMAL_Q: ("-22", "10"), LOGNORMAL_Q: ("1500000000", "10")},
    ),
]
