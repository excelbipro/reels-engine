"""Builds rp/schedule.json: one RankPotential challenge reel per day, 2 questions each,
opening with yesterday's answers. Re-run after adding questions to rp/questions.json."""
import json, datetime as dt, pathlib
HERE = pathlib.Path(__file__).parent
RAW = "https://raw.githubusercontent.com/excelbipro/reels-engine/main/rp/"
START = dt.date(2026, 12, 6)
END = dt.date(2026, 12, 20)
PLAY = "https://play.google.com/store/apps/details?id=com.rankpotential.app"
qs = [q for q in json.load(open(HERE / "questions.json", encoding="utf-8")) if q["ok"]]
days, prev, d, i = [], None, START, 0
while d <= END and i + 1 < len(qs):
    q1, q2 = qs[i], qs[i + 1]
    n = (d - START).days + 1
    clips = [RAW + q1["file"], RAW + q2["file"]]
    lines, overlays = [], []
    if prev:  # reveal yesterday's answers first, on yesterday's own question screens
        clips = [RAW + prev[0]["file"], RAW + prev[1]["file"]] + clips
        lines.append(f"#1: कल के answers! Question one का सही answer — {prev[0]['answer_voice']}।")
        lines.append(f"#2: और question two — {prev[1]['answer_voice']}। आपके कितने सही थे?")
        overlays = [{"line": 1, "text": f"ANSWER: {prev[0]['answer']}"},
                    {"line": 2, "text": f"ANSWER: {prev[1]['answer']}"}]
    a, b = (3, 4) if prev else (1, 2)
    lines += [f"#{a}: Day {n} — अब आज के दो questions! हर question के लिए आठ seconds।",
              f"#{a}: Question one — {q1['voice']}। पढ़ो और सोचो! [wait 8]",
              f"#{b}: Question two — {q2['voice']}। Timer शुरू! [wait 8]",
              f"#{b}: दोनों answers comment करो — सही answers कल के reel में। "
              f"ऐसी daily practice के लिए RankPotential Google Play पर free है — link in bio।"]
    script = " ".join(lines)
    key = f"rp-day{n:02d}-{d.isoformat()}"
    payload = {"name": f"{key}-r1", "brand": "RankPotential", "hook": f"DAY {n} • COMMENT करो!",
               "handle": "@rankpotential", "accent": "#F2B705", "clips": ",".join(clips), "script": script,
               "opts": {"keep_hook": True, "hook_top": True, "speed": 1.08, "overlays": overlays}}
    assert len(payload) <= 10, "GitHub accepts at most 10 top-level fields"
    caption = (f"🧠 RankPotential Daily Challenge — Day {n}\n"
               f"Q1: {q1['topic']}\nQ2: {q2['topic']}\n\n"
               f"Comment करो: Q1 ?, Q2 ? 👇 सही answers कल के reel में!\n"
               f"{'कल के answers: Q1 ' + prev[0]['answer'] + ', Q2 ' + prev[1]['answer'] + ' ✅' + chr(10) if prev else ''}"
               f"\nDaily practice. Analyse. Rank up. 🚀\n📲 Download FREE on Google Play: {PLAY}")
    days.append({"date": d.isoformat(), "key": key, "day": n,
                 "topic": f"Daily Challenge Day {n}: {q1['topic']} + {q2['topic']}",
                 "hook": payload["hook"], "script": script, "caption": caption,
                 "hashtags": "#JEE2027 #JEEMains #JEEAdvanced #NEET2027 #Physics #PhysicsQuestions #DailyChallenge #MCQ #QuizTime #CommentYourAnswer #ExamPreparation #IITJEE #StudyMotivation #RankPotential #StudentsOfIndia",
                 "video_url": f"https://excelbipro.github.io/reels-engine/v/{key}-r1.mp4",
                 "clip_urls": payload["clips"],
                 "answers": [q1["answer"], q2["answer"]],
                 "payload": json.dumps(payload, ensure_ascii=False)})
    prev, i, d = (q1, q2), i + 2, d + dt.timedelta(days=1)
json.dump({"days": days}, open(HERE / "schedule.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"{len(days)} days scheduled ({days[0]['date']} to {days[-1]['date']}); "
      f"{len(qs) - 2 * len(days)} question(s) left over")

# one small file per day, read by Make each morning
days_dir = HERE / "days"
days_dir.mkdir(exist_ok=True)
for f in days_dir.glob("*.json"):
    f.unlink()
for day in days:
    json.dump(day, open(days_dir / f"{day['date']}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
