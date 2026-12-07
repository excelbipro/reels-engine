"""Builds eb/days/YYYY-MM-DD.json for the daily ExcelBIPro reel.
One service folder per day in this order, repeating every 5 days; each repeat uses
the next script round (A -> B -> C -> A ...) so it never looks copy-pasted."""
import json, datetime as dt, pathlib
HERE = pathlib.Path(__file__).parent
START, END = dt.date(2026, 12, 8), dt.date(2026, 12, 31)
SERVICES = [  # (code, folder name, Drive folder id)
    ("CSD", "Custom Software Development", "1CozEMuhzobAezn1mpNHMP9_cTtrl3udU"),
    ("DCP", "Data Cleaning & Processing", "1_0UMfzBt2r5eb4wKkpMtYecSK2JTT5jA"),
    ("EA", "Excel Automation", "1Xid_jS7Fe2RaeqDX1sPDWQNrryQGEFg7"),
    ("MIS", "MIS Automation", "12u7bSMG1a0V80DLgQD3o6WnuXx15U1aj"),
    ("PBI", "Power BI Report Automation", "1LYJ4F4EWXb9TAO8gpUSKG4oKKPGEZLdC"),
]
CAPTION = {
    "CSD": ["Desktop app, web app, Android app या Excel button — आपके काम के लिए सही tool। 🛠️",
            "हम Python और VBA में आपके workflow के हिसाब से build करते हैं।"],
    "DCP": ["Duplicates, गलत dates, missing values… messy data से परेशान? 🧹",
            "हम उसे clean, validated और analysis-ready data में बदलते हैं — repeatable one-click tools के साथ।"],
    "EA": ["Excel में रोज़ का copy-paste, formula drag और manual merging? 😩",
           "हम वो tool बनाते हैं जो ये काम एक click में करे — VBA buttons से Python .exe tools तक।"],
    "MIS": ["Sales, collections, stock और expenses की MIS — हर दिन, हर हफ़्ते, हर महीने, automatically। 📊",
            "Multi-branch consolidation, KPI tracking और exception alerts के साथ।"],
    "PBI": ["Raw data से interactive Power BI dashboard तक — end-to-end। 📈",
            "Scheduled refresh, advanced DAX और हर role के लिए अलग view।"],
}
TAGS = {
    "CSD": "#ExcelBIPro #CustomSoftware #SoftwareDevelopment #DesktopApps #WebApps #MobileApps #AndroidApp #VBA #Python #ExcelTools #MSME #SmallBusinessIndia #CoachingInstitutes #BusinessAutomation #MadeInIndia",
    "DCP": "#ExcelBIPro #DataCleaning #DataProcessing #DataQuality #CleanData #DataValidation #Excel #ExcelTips #Deduplication #MISReporting #MSME #SmallBusinessIndia #BusinessAutomation #DataAnalytics #Automation",
    "EA": "#ExcelBIPro #ExcelAutomation #Excel #VBA #Macros #Python #ExcelTips #ExcelTools #DataAutomation #MSME #SmallBusinessIndia #OfficeProductivity #BusinessAutomation #Reconciliation #Automation",
    "MIS": "#ExcelBIPro #MISReports #MISAutomation #MIS #Reporting #KPI #CashFlow #Receivables #BusinessIntelligence #ExcelAutomation #MSME #SmallBusinessIndia #ManagementReporting #BusinessAutomation #Dashboard",
    "PBI": "#ExcelBIPro #PowerBI #PowerBIDashboard #DAX #DataVisualization #BusinessIntelligence #Dashboard #DataAnalytics #Reporting #KPI #MSME #SmallBusinessIndia #DataModelling #BusinessAutomation #Analytics",
}
CTA = "👉 Free consultation के लिए link in bio या excelbipro.com"


def load(code, v):
    lines = (HERE / "scripts" / f"{code}_{v}.txt").read_text(encoding="utf-8").strip().splitlines()
    hook = ""
    if lines[0].startswith("HOOK:"):
        hook, lines = lines[0][5:].strip(), lines[1:]
    return hook, " ".join(l.strip() for l in lines if l.strip())


out = HERE / "days"
out.mkdir(exist_ok=True)
for f in out.glob("*.json"):
    f.unlink()
d = START
while d <= END:
    k = (d - START).days
    code, name, folder = SERVICES[k % 5]
    v = "ABC"[(k // 5) % 3]
    hook, script = load(code, v)
    cap = ([hook + " 🤔"] if hook else []) + CAPTION[code] + [CTA]
    day = {"date": d.isoformat(), "service": name, "folder_id": folder, "round": v,
           "topic": f"{name} (round {v})", "hook": hook or name,
           "keep_hook": bool(hook), "hook_top": bool(hook), "speed": 1.05 if hook else 1.0,
           "script": script, "caption": "\n".join(cap), "hashtags": TAGS[code]}
    json.dump(day, open(out / f"{d.isoformat()}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(d, name, v)
    d += dt.timedelta(days=1)
