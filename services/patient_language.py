"""Patient appointment language. Extraction alone cannot reserve a visit."""
from datetime import datetime, timedelta
from difflib import SequenceMatcher
import json
import logging
import re
from itertools import islice
import unicodedata
from uuid import uuid4

from agents import appointment_ops as ops
from agents.appointment_policy import prefs
from agents.patient_features import EMERGENCY_KEYWORDS
from services.appointment_api import table

# Ordered, non-diagnostic routing choices. Resolve these names against the live catalog.
ROUTES = {
    "fever": ("General Medicine",), "common cold": ("General Medicine",),
    "throat pain": ("ENT","General Medicine"), "ear pain": ("ENT",),
    "nasal congestion": ("ENT","General Medicine"), "sinus problems": ("ENT",),
    "headache": ("General Medicine","Neurology"), "migraine": ("Neurology",),
    "skin rash": ("Dermatology",), "acne": ("Dermatology",), "hair loss": ("Dermatology",),
    "joint pain": ("Orthopedics","General Medicine"), "knee pain": ("Orthopedics",),
    "back pain": ("Orthopedics","General Medicine"), "bone pain": ("Orthopedics",),
    "tooth pain": ("Dentistry",), "eye irritation": ("Ophthalmology",),
    "blurred vision": ("Ophthalmology",), "stomach pain": ("Gastroenterology","General Medicine"),
    "persistent cough": ("Pulmonology","General Medicine"), "cough": ("General Medicine",),
    "urinary problems": ("Urology","General Medicine"), "menstrual problems": ("Gynecology",),
    "child health": ("Pediatrics",), "child fever": ("Pediatrics",),
    "dizziness": ("Neurology","General Medicine"), "skin allergy": ("Dermatology",),
    "itching": ("Dermatology",), "fracture": ("Orthopedics",), "vomiting": ("Gastroenterology","General Medicine"),
    "digestion problem": ("Gastroenterology",), "pregnancy": ("Gynecology",),
    "anxiety": ("Psychiatry",), "body pain": ("General Medicine",),
}
SYNONYMS = {
    "sore throat":"throat pain","pain in my throat":"throat pain","throat ache":"throat pain",
    "throat hurts":"throat pain","earache":"ear pain","cold":"common cold","runny nose":"common cold",
    "blocked nose":"nasal congestion","nose block":"nasal congestion","sinus":"sinus problems",
    "rash":"skin rash","skin issue":"skin rash","skin problem":"skin rash","skin problems":"skin rash",
    "backache":"back pain","back hurts":"back pain","toothache":"tooth pain","dental pain":"tooth pain",
    "belly pain":"stomach pain","stomach ache":"stomach pain","stomachache":"stomach pain",
    "abdominal pain":"stomach pain","blurred eyesight":"blurred vision","blurry vision":"blurred vision",
    "urinary problem":"urinary problems","period pain":"menstrual problems","child health concerns":"child health",
    "baby health":"child health","baby fever":"child fever","kid fever":"child fever","high temperature":"fever","head ache":"headache",
    "pain in my back":"back pain","pain in my knee":"knee pain","coughing":"cough",
}
CORRECTIONS = {
    "throught":"throat","throt":"throat","throght":"throat","feaver":"fever","fevr":"fever",
    "hedache":"headache","stomac":"stomach","stomuch":"stomach","pian":"pain",
    "cardiolgy":"cardiology","dermatolgy":"dermatology","neurologi":"neurology",
    "appt":"appointment","apointment":"appointment","appointmnt":"appointment","doc":"doctor",
    "tmrw":"tomorrow","tmr":"tomorrow","tommorow":"tomorrow","tomorow":"tomorrow",
    "pls":"please","plz":"please","wanna":"want to","drs":"doctors"
}
ALIASES = {
    "skin":"Dermatology","heart":"Cardiology","ent":"ENT","ear nose and throat":"ENT","ear nose throat":"ENT","otolaryngology":"ENT",
    "otolaryngologist":"ENT","ear specialist":"ENT","ent specialist":"ENT",
    "gp":"General Medicine","general physician":"General Medicine","family doctor":"General Medicine",
    "general practitioner":"General Medicine","general doctor":"General Medicine",
    "cardio":"Cardiology","heart specialist":"Cardiology","cardiologist":"Cardiology",
    "skin specialist":"Dermatology","dermatologist":"Dermatology","derma":"Dermatology",
    "neuro":"Neurology","neurologist":"Neurology","ortho":"Orthopedics","orthopaedics":"Orthopedics",
    "orthopedist":"Orthopedics","orthopedic":"Orthopedics","orthopaedic":"Orthopedics",
    "dentist":"Dentistry","eye doctor":"Ophthalmology","ophthalmologist":"Ophthalmology",
    "gastro":"Gastroenterology","gastroenterologist":"Gastroenterology","psychiatrist":"Psychiatry",
    "gynecologist":"Gynecology","gynaecology":"Gynecology","urologist":"Urology",
    "pulmonologist":"Pulmonology","pediatrician":"Pediatrics","paediatrician":"Pediatrics",
}
URGENT = tuple(EMERGENCY_KEYWORDS)+(
    "heart pain","breathing issue","breathing problem","unable to breathe","cannot catch my breath",
    "difficulty breathing","trouble breathing","cannot breathe","cant breathe","can t breathe",
    "sudden weakness","sudden numbness","sudden vision loss","sudden loss of vision",
    "suddenly lost vision","suddenly cannot see","loss of consciousness","lost consciousness",
    "passed out","chest pressure","chest tightness","severe breathlessness","vomiting blood",
    "sudden blurred vision","sudden blurry vision","sudden severe headache","severe chest pain",
)
GUIDANCE = ("Call local emergency services immediately. Do not wait for a routine appointment or a chat reply. "
            "This chat does not dispatch an ambulance.")
PERIODS = {"morning":("06:00","11:59"),"afternoon":("12:00","16:59"),"evening":("17:00","21:59")}
READ = ("VIEW_APPOINTMENTS","CHECK_APPOINTMENT_STATUS","VIEW_WAITLIST","VIEW_REPORTS",
        "VIEW_PRESCRIPTIONS","VIEW_NOTIFICATIONS","VIEW_MEDICAL_HISTORY")
FIND = ("FIND_DOCTOR","SEARCH_DOCTORS","CHECK_AVAILABILITY")


def normalize(message):
    s=unicodedata.normalize("NFKC",message).casefold()
    s=re.sub(r"\be[\s.\-]*n[\s.\-]*t\b","ent",s)
    s=re.sub(r"\b([ap])\.\s*m\.?",r"\1m",s)
    s=re.sub(r"[^\w:/]+"," ",s).strip()
    return " ".join(CORRECTIONS.get(w,w) for w in s.split())


def has(s,phrase):
    return " "+phrase+" " in " "+s+" "


def urgent(s):
    return any(has(s,w) for w in URGENT) or bool(re.search(
        r"\b(?:sudden(?:ly)?|severe)\b.{0,34}\b(?:weakness|weak|vision|eyesight|breath|breathing|chest|see)\b",s))


def nearby(term,options,threshold=.84):
    if len(term)<5 or len(term)>60:
        return None
    ranked=sorted(((SequenceMatcher(None,term,t).ratio(),t) for t in options
                   if t[:1]==term[:1] and abs(len(term)-len(t))<=3),reverse=True)
    if ranked and ranked[0][0]>=threshold and (len(ranked)==1 or ranked[0][0]-ranked[1][0]>.06):
        return ranked[0][1]


def classify(s):
    if urgent(s):
        return "EMERGENCY"
    if s in {"yes","ok","confirm","y","okay","yes please","yes confirm","confirm booking","go ahead"}:
        return "AFFIRMATIVE"
    if s in {"no","n","stop","exit","back","cancel","never mind","nevermind","forget it","no thanks"}:
        return "REJECT_ACTION"
    if s in {"hi","hello","hey","good morning","good evening"}:
        return "GREETING"
    if re.search(r"\b(?:how (?:can|do|to)|what (?:is|are)|can i|could i) (?:i )?(?:book|reschedule|cancel)\b",s):
        return "CLARIFY"
    if re.search(r"\b(?:do not|don t|dont|not|never|without|instead of|except)\b",s):
        return "CLARIFY"
    if re.search(r"\bwait(?:ing)? ?list\b",s):
        return "JOIN_WAITLIST" if re.search(r"\bjoin\b",s) else "VIEW_WAITLIST"
    if re.search(r"\b(reports?|test results?)\b",s) and "agent" not in s:
        return "VIEW_REPORTS"
    if re.search(r"\b(prescriptions?|rx)\b",s):
        return "VIEW_PRESCRIPTIONS"
    if re.search(r"\b(notifications?|alerts?)\b",s):
        return "VIEW_NOTIFICATIONS"
    if re.search(r"\b(medical history|medical records?|ehr)\b",s):
        return "VIEW_MEDICAL_HISTORY"
    if re.search(r"\b(reschedule|move|change)\b",s) and "appointment" in s:
        return "RESCHEDULE_APPOINTMENT"
    if re.search(r"\bcancel\b",s) and re.search(r"\b(appointment|booking)\b",s):
        return "CANCEL_APPOINTMENT"
    if re.search(r"\b(?:appointment|booking)s?\b",s) and re.search(r"\b(?:available|availability|open slots?)\b",s) and not re.search(r"\b(book|schedule|arrange|make|reserve)\b",s):
        return "CHECK_AVAILABILITY"
    if "appointment" in s and "status" in s:
        return "CHECK_APPOINTMENT_STATUS"
    if "appointment" in s and "follow up" not in s and ("history" in s or re.search(r"^(?:please )?(?:show|list|view|check|see|my|upcoming)\b",s)):
        return "VIEW_APPOINTMENTS"
    if re.search(r"\b(?:available|availability)\b",s) and re.match(r"(?:which|show|list|when|are|check)\b",s):
        return "CHECK_AVAILABILITY"
    if re.search(r"\b(?:find|look for|looking for|search|show|list)\b",s) and re.search(r"\b(?:doctors?|specialists?|slots?|physicians?|cardiologist|dermatologist)\b",s):
        return "SEARCH_DOCTORS" if "search" in s or "doctors" in s else "FIND_DOCTOR"
    if s in ("doctor appointment","i need an appointment","i want an appointment"):
        return "BOOK_APPOINTMENT"
    if re.search(r"^(?:(?:please|can you|could you|i want to|i need to|i would like to|i d like to|automatically|auto) )*(book|schedule|arrange|make|reserve)\b",s) or re.search(r"^(?:(?:i need|i want|i would like) (?:an? )?)?(appointment|consultation) for\b",s):
        return "BOOK_APPOINTMENT"
    if re.search(r"\b(?:available|availability|free slots?)\b",s):
        return "CHECK_AVAILABILITY"
    if re.search(r"\b(?:meet|consult|doctor|physician|see a|specialist)\b",s):
        return "FIND_DOCTOR"
    return "GENERAL_QUERY"


def extract(db,msg,at):
    s=normalize(msg)
    intent=classify(s)
    data=dict(intent=intent,symptoms=[],confidence="high",missing=[],authorized_action=None)
    ref=re.search(r"\bAPT[-\w]+",msg,re.I)
    if ref:
        data["reference"]=ref[0]
    if intent in READ or intent in ("EMERGENCY","AFFIRMATIVE","REJECT_ACTION","GREETING","CLARIFY"):
        return data
    days=re.findall(r"\b(?:today|tomorrow|\d{1,2}/\d{1,2}/\d{4})\b",s)
    periods=[p for p in PERIODS if has(s,p)]
    clocks=list(re.finditer(r"\b(\d{1,2})(?::(\d\d))?\s*(am|pm)\b|\b(\d{1,2}):(\d\d)\b",s))
    if len(days)>1 or len(periods)+len(clocks)>1:
        return data | dict(question="Which single date and time should I check?")
    if days:
        d=days[0]
        try:
            day=datetime.strptime(d,"%d/%m/%Y").date() if "/" in d else at.date()+timedelta(days=int(d=="tomorrow"))
            if not at.date()<=day<=at.date()+timedelta(days=365):
                raise ValueError
            data["day"]=str(day)
        except ValueError:
            return data | dict(question="Please give a future date as DD/MM/YYYY.")
    if periods:
        data["period"]=periods[0]
    if clocks:
        h,minute,ap,h24,m24=clocks[0].groups()
        try:
            t=datetime.strptime(f"{h}:{minute or '00'} {ap}","%I:%M %p") if ap else datetime.strptime(h24+":"+m24,"%H:%M")
            data["time"]=t.strftime("%H:%M")
        except ValueError:
            return data | dict(question="What time should I check? Include AM or PM.")
    data["delegate"]=bool(re.search(r"\b(?:any (?:available )?(?:doctor|physician)|choose (?:a doctor )?for me|auto book|automatically book)\b",s))
    catalog={normalize(name):(did,name) for did,name in db.execute("SELECT id,name FROM departments")}
    docs=list(db.execute("SELECT id,full_name,department_id,specialization FROM doctors"))
    names={}
    for did,name,dep,spec in docs:
        names.setdefault(normalize(name).removeprefix("dr "),[]).append((did,name,dep,spec))
    found=[n for n in names if n and has(s,n)]
    if len(found)==1 and len(names[found[0]])==1:
        did,name,dep,spec=names[found[0]][0]
        data.update(doctor=did,doctor_name=name,department=dep,specialty=spec)
    elif found:
        return data | dict(question="Several doctors match. What is the doctor's full name and department?")
    elif has(s,"dr"):
        name=re.split(r"\b(?:today|tomorrow|on|at|for|in)\b",s.split("dr ",1)[-1])[0].strip()
        possible=nearby(name,names,.8)
        if possible and len(names[possible])==1:
            return data | dict(question=f"Did you mean {names[possible][0][1]}? Please use the full name in your request.",confidence="tentative")
        return data | dict(question="Which doctor did you mean? Please give the full name or department.")
    phrases={**SYNONYMS,**{k:k for k in ROUTES}}
    aliases={**ALIASES,**{k:v[1] for k,v in catalog.items()}}
    specialties={}
    for _,_,dep,spec in docs:
        if spec:
            name=next((n for i,n in catalog.values() if i==dep),None)
            if name:
                label=normalize(spec)
                if label and label not in aliases:
                    aliases[label]=name
                    specialties[label]=spec
    symptoms=set()
    departments=set()
    rest=s
    for word in sorted(phrases,key=len,reverse=True):
        if has(rest,word):
            symptoms.add(phrases[word])
            rest=re.sub(r"\b"+re.escape(word)+r"\b"," ",rest)
    for alias in sorted(aliases,key=len,reverse=True):
        if has(rest,alias):
            departments.add(aliases[alias])
            if alias in specialties:
                data["specialty"]=specialties[alias]
            rest=re.sub(r"\b"+re.escape(alias)+r"\b"," ",rest)
    if data.get("doctor"):
        rest=rest.replace(found[0]," ")
    rest=re.sub(r"\b(?:\d{1,2}/\d{1,2}/\d{4}|\d{1,2}(?::\d\d)?\s*(?:am|pm)|\d{1,2}:\d\d)\b"," ",rest)
    data["remaining"]=" ".join(re.sub(r"\b(?:book|schedule|arrange|reserve|make|an|the|a|appointment|consultation|please|my|me|for|to|with|on|at|in|i|need|want|would|like|can|could|you|auto|automatically|available|any|doctor|physician|dr|today|tomorrow|morning|afternoon|evening|choose)\b"," ",rest).split())
    data["symptoms"]=sorted(symptoms)
    if not symptoms and not departments and not data.get("doctor"):
        term=re.sub(r"\b(i|a|for|an|my|have|need|appointment|doctor|book|please|the|with|tomorrow|today|in|morning|painful)\b"," ",s)
        term=" ".join(term.split())
        guess=nearby(term,list(phrases)+list(aliases))
        if guess:
            return data | dict(question=f"Did you mean {guess}? Please enter the intended symptom or department.",confidence="tentative")
    if len(departments)>1:
        return data | dict(question="Which department would you prefer: "+" or ".join(sorted(departments))+"?")
    candidates={next((normalize(n) for n in ROUTES[sym] if normalize(n) in catalog),None) for sym in symptoms}
    if None in candidates or any(normalize(n) not in catalog for n in departments):
        return data | dict(question="That service isn't listed here. Please contact reception for the right department.")
    if len(candidates)>1 and not departments:
        return data | dict(question="Which concern should I use for routing: "+" or ".join(sorted(symptoms))+"?")
    target=normalize(next(iter(departments))) if departments else next(iter(candidates),None)
    if target:
        dep,name=catalog[target]
        if data.get("department",dep)!=dep:
            return data | dict(question="The doctor and requested department differ. Which should I use?")
        data.update(department=dep,department_name=name)
    if data.get("doctor"):
        data["department_name"]=next(n for i,n in catalog.values() if i==data["department"])
    if intent=="GENERAL_QUERY":
        if data.get("doctor"):
            intent="SELECT_DOCTOR"
        elif symptoms:
            intent="PROVIDE_SYMPTOM"
        elif departments:
            intent="SELECT_DEPARTMENT"
        elif days or clocks or periods:
            intent="PROVIDE_DATE" if days else "PROVIDE_TIME"
        else:
            data["confidence"]="unknown"
    if data.get("day") and (periods or clocks):
        data["provided"]=["PROVIDE_DATE","PROVIDE_TIME"]
    if intent=="BOOK_APPOINTMENT" and not data.get("department"):
        data["missing"].append("department")
    data["intent"]=intent
    return data



def suggestion(msg):
    """Model output is a clarification hint only. Never send identifiers or free text."""
    from utils import gemini_chatbot as ai
    if not ai._client:
        return
    allowed=set("i am would like need want to get have my see having feel feeling visit consult see meet arrange look up check set an a with doctor appointment consultation for hurts hurt aches sore painful temperature running hot coughing congested nose book find available doctors slots".split())
    allowed.update(" ".join([*ROUTES,*SYNONYMS,*ALIASES]).split())
    words=[w for w in normalize(msg).split() if w in allowed][:36]
    if len(words)<2:
        return
    options=["BOOK_APPOINTMENT",*FIND,"PROVIDE_SYMPTOM","GENERAL_QUERY"]
    departments=sorted(set(ALIASES.values()))
    try:
        schema={"type":"OBJECT","properties":{
            k:{"type":"STRING","enum":values} for k,values in (
                ("intent",options),("symptom",["unknown",*ROUTES]),("department",["unknown",*departments]))},
                "required":["intent","symptom","department"]}
        raw=ai._client.models.generate_content(model=ai.GEMINI_MODEL,
            contents="Classify this scheduling phrase. Use unknown if unclear. Do not diagnose. "+" ".join(words),
            config={"response_mime_type":"application/json","response_schema":schema,"http_options":{"timeout":3500}})
        answer=json.loads(raw.text)
        if set(answer)!=set(schema["properties"]) or any(answer[k] not in v["enum"] for k,v in schema["properties"].items()):
            raise ValueError
        if answer["symptom"]!="unknown":
            return "Did you mean "+answer["symptom"]+"? Please enter your symptom or preferred department."
        if answer["department"]!="unknown":
            return "Would you like me to check "+answer["department"]+"? Please enter your preferred department."
        if answer["intent"] in (*FIND,"BOOK_APPOINTMENT"):
            return "Would you like to find a doctor or book an appointment? Include a department or symptom."
    except Exception as exc:
        logging.getLogger(__name__).warning("Intent extraction unavailable (%s)",type(exc).__name__)


def slots(db,pid,doc,first,last,state,at,p):
    start,end=PERIODS.get(state.get("period"),("00:00","23:59"))
    day=first
    while day<=last:
        if not p["days"] or day.isoweekday() in p["days"]:
            listed={r[1]:r[0] for r in db.execute(
                "SELECT id,slot_time FROM doctor_slots WHERE doctor_id=? AND slot_date=?",(doc["id"],str(day)))}
            for t in ops.times(db,doc,str(day)):
                if (start<=t<=end and p["start"]<=t<=p["end"] and state.get("time",t)==t
                        and ops.eligible(db,pid,doc["id"],str(day),t,at=at)):
                    yield dict(slot_id=listed.get(t,0),date=str(day),time=t)
        day+=timedelta(days=1)


def guide(db,pid,frame,ctx,at,msg):
    """Return (response, next context, validated planning request). A search cannot grant consent."""
    def reply(message,context=None,**extra):
        return dict(success=True,reply=message,message=message,response=message,reply_type="text",
                    intent=frame["intent"],table=dict(columns=[],rows=[]),**extra),context or {},None

    s=normalize(msg)
    intent=frame["intent"]
    old=ctx.get("routing",{})
    if intent=="REJECT_ACTION":
        return reply("Stopped. No appointment was changed.")
    if intent=="CLARIFY":
        return reply("What would you like to do? Please specify one request. No appointment was changed.")
    if intent=="AFFIRMATIVE" or intent in READ or intent in ("GREETING","CANCEL_APPOINTMENT","RESCHEDULE_APPOINTMENT","JOIN_WAITLIST"):
        return
    if re.search(r"\b(?:departments|preferences|agent|follow up|profile|reminders|medicines|history|beds|help)\b",s) and intent!="BOOK_APPOINTMENT":
        return
    delegated=old and s in ("any doctor","any available doctor","with any available doctor","choose for me")
    fresh=(intent=="BOOK_APPOINTMENT" or intent in FIND) and not delegated
    state={} if fresh else old.copy()
    booking=intent=="BOOK_APPOINTMENT" if fresh else state.get("intent")=="BOOK_APPOINTMENT"
    state["intent"]="BOOK_APPOINTMENT" if booking else "FIND_DOCTOR"
    context={"routing":state}
    if frame.get("question"):
        # Do not carry an earlier department or numeric choices through ambiguity.
        context={"routing":{"intent":state["intent"]}}
        return reply(frame["question"],context)
    if s.isdecimal() and old:
        which="slots" if ctx.get("slots") else "doctors"
        items=ctx.get(which,[])
        if len(s)>4 or not 1<=int(s)<=len(items):
            return reply("Please choose a number from the last list.",ctx)
        item=items[int(s)-1]
        if which=="slots":
            if not booking:
                return reply("To reserve this slot, say 'Book an appointment' with the doctor, day and time.",ctx)
            when=datetime.fromisoformat(item["date"]+" "+item["time"])
            token=uuid4().hex
            context.update(patient_chat_state="CONFIRM_BOOKING",patient_confirmation=token,
                patient_selected_doctor={"doctor_id":state["doctor"]},patient_selected_slot=item)
            return reply(f"Confirm booking with {state['doctor_name']} on {when:%d/%m/%Y at %I:%M %p}? Reply yes or no.",context,confirmation=token)
        state.update(item)
    elif intent=="GENERAL_QUERY":
        if old:
            return reply("Please enter a department, symptom, date, time or a number from the list.",ctx)
        return
    if frame.get("department"):
        for k in ("doctor","doctor_name","specialty","symptoms"):
            state.pop(k,None)
    if frame.get("period") or frame.get("time"):
        state.pop("period",None)
        state.pop("time",None)
    for k in ("department","department_name","doctor","doctor_name","day","time","period","delegate","specialty","symptoms"):
        if frame.get(k):
            state[k]=frame[k]
    p=prefs(db,pid)
    if not state.get("department") and booking and p["department_id"] and state.get("delegate") and not frame.get("remaining"):
        state["department"]=p["department_id"]
    dep=state.get("department")
    if not dep and booking and frame.get("remaining") and state.get("delegate"):
        return reply("I could not match that request. Please specify the doctor or department and preferred date.")
    if not dep and (booking or not (state.get("day") or intent=="CHECK_AVAILABILITY")):
        state["missing"]=["department"]
        return reply("Which department, doctor or symptom should I check?",context)
    # An unparsed restriction (e.g. 'after 10' or a name we missed) must never
    # silently widen the patient's authorization.
    if booking and not s.isdecimal() and not delegated:
        remaining=frame.get("remaining",s)
        if re.search(r"\b(?:after|before|except|only|unless|between|or|if|next|later|earlier|instead|not)\b",s) or remaining:
            return reply("Please specify the exact department or doctor and one date and time, or say 'any available doctor'.")
    if booking and state.get("time") and not state.get("day"):
        state["missing"]=["day"]
        return reply("Which date should I check for that time?",context)
    state.pop("missing",None)
    automatic=(booking and (state.get("delegate") or p["select_doctor"] or p["doctor_id"] or
               (state.get("doctor") and state.get("day"))) and not s.isdecimal())
    if automatic and (intent=="BOOK_APPOINTMENT" or delegated or intent in ("PROVIDE_DATE","PROVIDE_TIME","SELECT_DOCTOR") or
                      (old.get("delegate") and not old.get("department") and intent in ("PROVIDE_SYMPTOM","SELECT_DEPARTMENT"))):
        goal={k:state[k] for k in ("department","doctor","day","period","time","specialty","delegate") if k in state}
        return None,None,dict(kind="book",**goal)
    first=datetime.fromisoformat(state["day"]).date() if state.get("day") else at.date()
    last=first if state.get("day") else first+timedelta(days=ops.HORIZON if dep else 1)
    prefix=("I understood "+", ".join(state["symptoms"])+". " if state.get("symptoms") else "")
    prefix+=state.get("department_name","Available doctors")+" · "
    options=[]
    for doc in db.execute("""SELECT * FROM doctors WHERE (? IS NULL OR department_id=?)
                            AND lower(availability_status) IN ('available','active') ORDER BY full_name""",(dep,dep)):
        if any(d and doc["id"]!=d for d in (state.get("doctor"),p["doctor_id"])):
            continue
        if state.get("specialty") and doc["specialization"]!=state["specialty"]:
            continue
        if p["department_id"] and doc["department_id"]!=p["department_id"]:
            continue
        available=slots(db,pid,doc,first,last,state,at,p)
        if state.get("doctor"):
            choices=list(islice(available,24))
            if not choices:
                continue
            choices.sort(key=lambda x:(x["date"],not x["slot_id"]))
            context["slots"]=choices
            rows=[[i,datetime.fromisoformat(x["date"]+" "+x["time"]).strftime("%d/%m/%Y at %I:%M %p")]
                  for i,x in enumerate(choices,1)]
            prompt=" Choose a slot number." if booking else " Say 'book' with the doctor, date and time to reserve."
            title=prefix+"Available slots for "+doc["full_name"]+" from "+rows[0][1]+"."+prompt
            return table(title,["#","Date and time"],rows),context,None
        slot=next(available,None)
        if slot:
            options.append((datetime.fromisoformat(slot["date"]+" "+slot["time"]),doc))
    if not options:
        return reply(prefix+"No available slots within those hours and preferences. Which other date or department should I check?",context)
    options.sort(key=lambda pair:pair[0])
    state["missing"]=["doctor"] if booking else []
    context["doctors"]=[dict(doctor=d["id"],doctor_name=d["full_name"],department=d["department_id"],
                          department_name=d["department"]) for _,d in options]
    rows=[[i,d["id"],d["full_name"],d["department"],t.strftime("%d/%m/%Y %I:%M %p")] for i,(t,d) in enumerate(options,1)]
    prompt="Please choose a doctor by number, or give a preferred day and time."
    if booking:
        prompt+=" You can also say 'any available doctor'."
    return table(prefix+prompt,["#","ID","Doctor","Department","First slot"],rows),context,None
