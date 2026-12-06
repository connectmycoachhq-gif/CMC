"""Starting content for the mentorship marketplace and the Our Story page.

Everything here is only a first draft loaded into the database: owners rewrite it in
Owner > Our Story, Owner > Mentorship > Categories and Owner > Site content. Nothing on
those pages is hardcoded in templates.

`ensure_default_content(get_model)` only adds what is missing, so it is safe to run from a
migration (with the historical app registry) and from `seed_demo` after a database flush.
"""

PATHWAY_DISCLAIMER = (
    "College pathway analysis is educational guidance only. It is not a guarantee of recruitment, admission, "
    "scholarships, or roster placement."
)

CATEGORIES = [
    dict(
        slug="college-pathway", order=1, icon="compass", name="College Pathway Analysis",
        tagline="Help players understand their potential college soccer pathway.",
        description="Mentors share what they learned going through recruiting themselves, so players and families can make "
                    "informed decisions about the next step.",
        topics="College pathway recommendations\nD1, D2, D3, NAIA, and JUCO comparisons\nRecruiting timeline guidance\n"
               "Advice on contacting college coaches\nUnderstanding what college coaches look for\n"
               "Player evaluation and development recommendations\n"
               "Guidance on identifying schools that match the player's level and goals\nQuestions to ask college coaches\n"
               "Advice on navigating the recruiting process",
        disclaimer=PATHWAY_DISCLAIMER,
    ),
    dict(
        slug="in-game-breakdown", order=2, icon="film", name="In-Game Breakdown",
        tagline="Submit game footage for a mentor to review.",
        description="Mentors review full games or selected clips and give written feedback, plus video or audio feedback where they offer it.",
        topics="Positioning\nDecision-making\nMovement off the ball\nPassing choices\nDefensive positioning\nAttacking movements\n"
               "Strengths and weaknesses\nTactical recommendations\nWhat the player could have done differently",
    ),
    dict(
        slug="highlight-film", order=3, icon="play", name="Highlight Film Breakdown",
        tagline="Submit your highlight video for feedback before college coaches see it.",
        description="Mentors review the video the way a college coach would and give timestamps and specific recommendations.",
        topics="Quality of clips\nClip selection\nPositioning and decision-making\nVideo structure\nFirst impression\n"
               "Length and pacing\nWhether the video shows the player's strengths\nHow to improve the video for college coaches",
    ),
    dict(
        slug="training-development", order=4, icon="trend", name="Training & Player Development",
        tagline="Personalized training recommendations for your position, experience, goals, and current level.",
        description="",
        topics="Technical development\nPosition-specific development\nSpeed and agility\nStrength and conditioning\nSoccer fitness\n"
               "Ball mastery\nTactical awareness\nGame intelligence\nTraining consistency\nPreparation before college seasons",
    ),
    dict(
        slug="college-lifestyle", order=5, icon="graduation", name="College Soccer Lifestyle & D1 Insight",
        tagline="Real insight into what playing college soccer is actually like.",
        description="Advice from someone who has lived the college soccer environment.",
        topics="What life as a D1 soccer player looks like\nBalancing academics and soccer\nCollege training schedules\n"
               "Managing school, travel, and competition\nExpectations from college coaches\n"
               "Adjusting to the physical demands of college soccer\nTeam culture\nMental preparation\nTime management\n"
               "Building relationships with teammates and coaches\nHow to stand out in training\nHow to earn playing time\n"
               "What it takes to remain successful at the college level",
    ),
    dict(
        slug="career-advice", order=6, icon="briefcase", name="Career Advice & Long-Term Development",
        tagline="Plan for the long game, on and off the field.",
        description="",
        topics="Long-term soccer development\nSetting realistic goals\nBuilding a player development plan\nNavigating setbacks\n"
               "Building confidence\nUnderstanding the professional pathway\nBalancing soccer with future career opportunities\n"
               "Making the most of the college experience",
    ),
]

# (page, key, order, fields, items). Items are (title, text, icon, link_url).
SECTIONS = [
    # ---------- Mentorship landing page ----------
    ("mentorship", "hero", 1, dict(
        nav_label="Mentorship", eyebrow="Mentorship",
        headline="Learn From Players Who Have Been There.",
        subheadline="Get direct access to college soccer players and experienced mentors who understand the recruiting process, "
                    "the demands of college soccer, and what it takes to reach the next level.",
    ), [
        ("Find Your Mentor", "", "", "/mentorship/mentors/"),
        ("Become a Mentor", "", "", "/mentorship/apply/"),
    ]),
    ("mentorship", "values", 2, dict(
        nav_label="What mentors help with", eyebrow="What mentorship covers",
        headline="Guidance for every step of the journey.",
        subheadline="Book live video sessions or send footage for a detailed review.",
    ), [
        ("College Pathway & Recruiting Guidance", "Timelines, divisions, contacting coaches and finding schools that fit your level and goals.", "compass", "/mentorship/mentors/?category=college-pathway"),
        ("In-Game Performance Analysis", "Send a full game or selected clips and get a breakdown of your positioning, decisions and movement.", "film", "/mentorship/mentors/?category=in-game-breakdown"),
        ("Highlight Film & Recruitment Video Reviews", "Find out how a college coach will see your highlight video, with timestamps and fixes.", "play", "/mentorship/mentors/?category=highlight-film"),
        ("Training & Player Development", "Personalized training recommendations for your position, experience, goals and current level.", "trend", "/mentorship/mentors/?category=training-development"),
        ("College Soccer Lifestyle & Career Advice", "What college soccer is really like, and how to plan your long-term development.", "graduation", "/mentorship/mentors/?category=college-lifestyle"),
    ]),
    ("mentorship", "how", 3, dict(
        nav_label="How it works", eyebrow="How it works",
        headline="From first question to your next level.",
    ), [
        ("Discover your mentor", "Filter by division, position, expertise, price and rating. Every profile shows real reviews.", "people", ""),
        ("Choose a package", "30 or 60 minute live sessions, or a film review delivered to your dashboard.", "target", ""),
        ("Book and pay securely", "Pick a time in your own time zone and pay by card. You get a confirmation right away.", "shield", ""),
        ("Meet and get feedback", "Join the video call from your dashboard and keep every breakdown and recommendation.", "chat", ""),
        ("Keep developing", "Save action items and goals to your development plan and book again when you're ready.", "chart", ""),
    ]),
    ("mentorship", "trust", 4, dict(
        nav_label="Trust", eyebrow="Built on trust",
        headline="Every mentor is reviewed before they appear here.",
        note=PATHWAY_DISCLAIMER + " Mentors share their own experience and opinions.",
    ), [
        ("Verified playing history", "We check each mentor's college roster or playing record before approval.", "check", ""),
        ("Background-checked", "Mentors meet young players on video, so every mentor needs a clear background check.", "shield", ""),
        ("Secure payments", "Cards are handled by our payment provider. We never store card numbers.", "key", ""),
        ("Private footage", "Your videos are only visible to the mentor you booked.", "film", ""),
    ]),
    ("mentorship", "cta", 5, dict(
        nav_label="Get started", eyebrow="Your next step",
        headline="The players who made it are ready to help.",
        subheadline="Find the mentor who has been where you want to go.",
    ), [
        ("Find Your Mentor", "", "", "/mentorship/mentors/"),
        ("Become a Mentor", "", "", "/mentorship/apply/"),
    ]),

    # ---------- Our Story page ----------
    ("story", "hero", 1, dict(
        nav_label="Our Story", eyebrow="Our story",
        headline="The story behind ConnectMyCoach.",
        subheadline="Why we are building a place where young players can learn from people who have walked the path.",
    ), []),
    ("story", "mission", 2, dict(
        nav_label="Our Mission", eyebrow="Our Mission",
        headline="CREATING OPPORTUNITIES. DEVELOPING PLAYERS. CHANGING THE GAME.",
        body="We believe every soccer player deserves access to the resources, guidance, and opportunities needed to reach their full potential.\n\n"
             "The pathway to college soccer can be difficult to navigate. Players and families often struggle to find the right guidance, "
             "understand the recruiting process, access meaningful feedback, and connect with people who have experienced the journey themselves.\n\n"
             "Our mission is to bridge that gap.\n\n"
             "We are building a platform that connects aspiring soccer players with the knowledge, mentorship, resources, and opportunities "
             "needed to develop both on and off the field.\n\n"
             "Whether it's finding the right college pathway, improving through detailed game analysis, learning from current college athletes, "
             "or understanding what it takes to succeed at the next level, we want to make those resources more accessible.\n\n"
             "We are here to help players turn potential into opportunity.",
    ), []),
    ("story", "vision", 3, dict(
        nav_label="Our Vision", eyebrow="Our Vision",
        headline="BUILDING THE FUTURE OF SOCCER DEVELOPMENT.",
        body="We envision a soccer community where players are no longer limited by a lack of information, connections, or guidance.\n\n"
             "A community where aspiring athletes can learn from experienced players, receive meaningful development advice, understand "
             "their opportunities, and take control of their soccer journey.\n\n"
             "We want to help create a more connected and accessible pathway from youth soccer to the collegiate level and beyond.",
    ), []),
    ("story", "founders", 4, dict(
        nav_label="Meet the Founders", eyebrow="Meet the Founders",
        headline="THE PEOPLE BEHIND THE PLATFORM",
        subheadline="Built from a passion for soccer. Driven by a desire to create opportunities.",
    ), []),
    ("story", "problem", 5, dict(
        nav_label="The Problem We're Solving", eyebrow="The Problem We're Solving",
        headline="THE SOCCER PATHWAY SHOULDN'T BE A GUESSING GAME.",
        subheadline="Talent is everywhere. Clear guidance is not.",
    ), [
        ("", "Players don't always know what college coaches are looking for.", "", ""),
        ("", "Families struggle to understand the recruiting process.", "", ""),
        ("", "Players have limited access to experienced college athletes who can provide guidance.", "", ""),
        ("", "Many players don't know how to properly evaluate their game footage.", "", ""),
        ("", "Finding the right college fit can be overwhelming.", "", ""),
        ("", "Players often lack personalized feedback and direction.", "", ""),
        ("", "Access to meaningful soccer development resources can be difficult.", "", ""),
    ]),
    ("story", "solution", 6, dict(
        nav_label="How We Help", eyebrow="How we help",
        headline="Experience, shared.",
        subheadline="We connect players with people who have already made the journey, and give them the tools to keep improving.",
    ), [
        ("Mentorship", "One-on-one time with current and former college players who have been through recruiting themselves.", "people", ""),
        ("Player development", "Game and highlight film breakdowns, training recommendations, and a development plan to track progress.", "trend", ""),
        ("Recruiting guidance", "Practical advice on timelines, contacting college coaches, and finding schools that match a player's level and goals.", "compass", ""),
        ("Access to soccer knowledge", "Honest insight into college soccer, from training schedules to balancing academics, from people who lived it.", "key", ""),
    ]),
    ("story", "values", 7, dict(
        nav_label="Our Core Values", eyebrow="Our Core Values",
        headline="What guides everything we build.",
    ), [
        ("ACCESS", "Making valuable soccer knowledge and mentorship more accessible.", "key", ""),
        ("DEVELOPMENT", "Helping players continuously improve their technical, tactical, physical, and mental abilities.", "trend", ""),
        ("COMMUNITY", "Connecting players, mentors, families, and people who share a passion for the game.", "people", ""),
        ("OPPORTUNITY", "Helping players better understand their pathways and make informed decisions about their futures.", "compass", ""),
        ("AUTHENTICITY", "Providing real insight from people who have experienced the soccer journey themselves.", "star", ""),
    ]),
    ("story", "different", 8, dict(
        nav_label="Why We're Different", eyebrow="Why We're Different",
        headline="MORE THAN A PLATFORM. A COMMUNITY BUILT AROUND PLAYER DEVELOPMENT.",
        note="ConnectMyCoach is designed to connect players with experience and knowledge. We do not promise or guarantee "
             "scholarships, recruitment, admission, roster spots, or playing opportunities.",
    ), [
        ("Direct mentorship from current and former college players.", "", "people", ""),
        ("Real college soccer insight.", "", "graduation", ""),
        ("Personalized game and highlight film breakdowns.", "", "film", ""),
        ("College pathway analysis.", "", "compass", ""),
        ("Training and development recommendations.", "", "trend", ""),
        ("Practical recruiting guidance.", "", "target", ""),
        ("A community focused on helping players succeed.", "", "star", ""),
    ]),
    ("story", "message", 9, dict(
        nav_label="A Message From Our Founders", eyebrow="From the founders",
        headline="A MESSAGE FROM OUR FOUNDERS",
        body="We created this platform because we believe there is more to player development than simply getting on the field and training.\n\n"
             "Having access to the right information, people, guidance, and opportunities can make a meaningful difference in a player's journey.\n\n"
             "We want to build something that gives the next generation of soccer players access to the knowledge and experiences that can help them grow.\n\n"
             "Our goal is simple: create a community that helps players become better athletes, make more informed decisions, and pursue their goals with confidence.\n\n"
             "This is bigger than soccer. It's about creating opportunities, building relationships, and helping the next generation succeed.",
        note="The ConnectMyCoach founders",
    ), []),
    ("story", "cta", 10, dict(
        nav_label="Join Our Community", eyebrow="Join our community",
        headline="YOUR JOURNEY. YOUR POTENTIAL. YOUR NEXT OPPORTUNITY.",
        subheadline="Whether you're an aspiring player, an experienced college athlete, a mentor, or someone who believes in developing "
                    "the next generation, there's a place for you here.",
    ), [
        ("Explore Mentorship", "", "", "/mentorship/"),
        ("Join Our Community", "", "", "/signup/"),
        ("Become a Mentor", "", "", "/mentorship/apply/"),
    ]),
]

PLACEHOLDER_FOUNDERS = [
    dict(order=1, name="[Founder name]", role_title="[Founder title, e.g. Co-Founder & CEO]"),
    dict(order=2, name="[Founder name]", role_title="[Founder title, e.g. Co-Founder]"),
]
PLACEHOLDER_FOUNDER_FIELDS = dict(
    bio="[Short biography. Replace this in Owner > Our Story.]",
    soccer_background="[Soccer background]",
    playing_experience="[Playing experience]",
    education="[Education or college background]",
    why_founded="[Why this founder helped create the platform]",
    is_placeholder=True,
)

MENTOR_AGREEMENT = dict(
    slug="mentor-agreement", title="Mentor Agreement", kind="agreement", audience="mentor", requires_acceptance=True,
    summary="Your agreement with ConnectMyCoach as an independent mentor.",
    body=(
        "PLACEHOLDER TEXT FOR THE MVP. A licensed attorney must write or review this document before launch. It is here so the "
        "acceptance and versioning flows can be tested.\n\n"
        "You are an independent mentor, not an employee. You set your own prices and availability.\n\n"
        "ConnectMyCoach keeps a platform commission of between 25% and 30% of each payment, as shown when you create a package. "
        "You are paid the rest through our payment provider after the session or review is complete.\n\n"
        "You share your own experience and opinions. You will never promise or guarantee recruitment, admission, scholarships, "
        "roster placement or playing time.\n\n"
        "You keep a clear background check, keep every conversation with a minor professional and on the platform, and never "
        "share or download a player's footage except to review it.\n\n"
        "You keep player information private and only use it to deliver the service that was booked."
    ),
)


def ensure_default_content(get_model):
    """Add any default content that is missing. `get_model(app_label, model_name)` returns a model class."""
    Category = get_model("mentorship", "MentorshipCategory")
    for c in CATEGORIES:
        Category.objects.get_or_create(slug=c["slug"], defaults={k: v for k, v in c.items() if k != "slug"})

    Section = get_model("core", "StorySection")
    Item = get_model("core", "StoryItem")
    for page, key, order, fields, items in SECTIONS:
        section, created = Section.objects.get_or_create(page=page, key=key, defaults=dict(order=order, **fields))
        if created:
            for i, (title, text, icon, link) in enumerate(items, start=1):
                Item.objects.create(section=section, title=title, text=text, icon=icon, link_url=link, order=i)

    Founder = get_model("core", "Founder")
    if not Founder.objects.exists():
        for f in PLACEHOLDER_FOUNDERS:
            Founder.objects.create(**f, **PLACEHOLDER_FOUNDER_FIELDS)

    Legal = get_model("core", "LegalDocument")
    Legal.objects.get_or_create(slug=MENTOR_AGREEMENT["slug"], defaults={k: v for k, v in MENTOR_AGREEMENT.items() if k != "slug"})
