"""Small Russian dialogue model. No network, downloads, dependencies or user training.

An inverted TF-IDF index of character n-grams recognizes paraphrases. A trigram
language model per dialogue act generates short utterances. Follow-ups carry
slots (time, conversational topic, name) only inside this chat's RAM context.
"""
import math
import operator
import random
import re
from collections import Counter, defaultdict

# Synthetic, deliberately narrow training set. Nothing is learned from Telegram.
SAMPLES = {
    "hello": "привет|привет друг|привет дима|дима|приветик|салют|здравствуй|здравствуйте|здарова|здорова|прив|салам|добрый день|доброе утро|добрый вечер|хай|йо|ку|привед|hello|hi",
    "how": "как дела|как ты|как сам|как жизнь|как оно|как настроение|как твои дела|чё как|что нового|как день|нормально всё|как делишки|как поживаешь|как у тебя дела",
    "identity": "ты кто|кто ты|ты бот|как тебя зовут|это дима|с кем говорю|кто отвечает|ты человек|ты нейросеть|ты настоящий|ты робот",
    "doing": "что делаешь|чем занят|что ты сейчас делаешь|чем занимаешься|чем маешься|что там делаешь|что у тебя",
    "phone": "есть номер|номер есть|дай номер|скинь номер телефона|как с ним связаться|мне нужен его телефон|можно номер димы|его номер|какой номер|контакты димы|как дозвониться|телефон дашь",
    "call": "позвони|я хочу с ним поговорить|хочу поговорить с димой|не могу дозвониться|пусть позвонит|набери|можно набрать|хочу созвониться|перезвони мне|созвонимся|позвонить|давай созвонимся|можешь позвонить|жду звонка|нужен звонок",
    "when": "когда ответит|когда будешь|когда освободится|сколько ждать|когда освободишься|когда|во сколько|скоро будешь|когда вернется|когда он придет|когда будет дима",
    "where": "где ты|где дима|ты где|где он|какой адрес|где живешь|дай адрес|скинь геолокацию|ты дома",
    "online": "ты тут|на связи|ты занят|ты свободен|можешь ответить|есть кто живой|алло|ты здесь|почему молчишь|почему не отвечаешь|ответь мне|эй|ты спишь|ты меня слышишь",
    "meet": "давай встретимся|хочу назначить встречу|хочу встретиться|когда встреча|пошли гулять|можем встретиться|когда встретимся|встретимся завтра|встреча|поехали гулять|увидимся сегодня|пойдём на кофе|приедешь|го гулять|давай увидимся",
    "place": "где встретимся|в кафе|у дома|у подъезда|в парке|в центре|на улице|у входа|на парковке|на остановке",
    "message": "передай диме|можешь ему передать|напомни ему|передашь сообщение|пусть ответит|напиши диме|скажи ему|передай привет",
    "good": "всё хорошо|хорошо|нормально|норм|отлично|круто|класс|супер|прекрасно|я рад|настроение огонь|заебись|отличный день|всё ок",
    "bad": "плохо|не очень|устал|паршиво|грустно|не в порядке|мне тяжело|плохой день|мне одиноко|устала|поссорились|настроения нет|так себе|хреново",
    "thanks": "спасибо|благодарю|пасиб|спс|от души|спасибо большое|красавчик",
    "bye": "до встречи|пока|до свидания|спокойной ночи|удачи|увидимся|доброй ночи|до завтра|прощай",
    "yes": "да|ага|хорошо договорились|ладно|давай|ок|окей|понял|поняла|договорились|конечно|согласен|ясно",
    "no": "нет|неа|не хочу|не надо|не нужно|не знаю|не уверен|передумал|хз",
    "wait": "не срочно|это не срочно|подожду|не горит|потом|как сможет|не спеши|не к спеху|несрочно",
    "talk": "давай поговорим|мне скучно|развлеки меня|хочу поговорить|о чем поговорим|поболтаем|что посоветуешь|давай просто пообщаемся|чем заняться",
    "joke": "расскажи шутку|пошути|рассмеши|расскажи анекдот|давай анекдот|шутка|прикол",
    "film": "кино|какой фильм посмотреть|что посмотреть|посоветуй кино|фильм|сериал|давай про кино|люблю фильмы",
    "music": "музыка|о музыке|какую музыку слушаешь|что послушать|включи песню|люблю музыку|посоветуй музыку|музыку",
    "food": "что приготовить|что поесть|еда|что на ужин|посоветуй блюдо|что приготовить на ужин|хочу кушать",
    "sport": "спорт|про спорт|люблю футбол|тренировка|как начать бегать|футбол",
    "work": "по работе|про работу|работаю|на работе|рабочий вопрос|насчет работы|по поводу заказа|есть дело|деловой вопрос",
    "help": "помоги|что ты умеешь|как ты работаешь|что можешь|мне нужна помощь|можешь помочь|есть вопрос|нужна помощь",
    "again": "ещё|еще один|другой вариант|что ещё|давай ещё|другую|расскажи еще|ещё один вариант",
    "name": "как меня зовут|помнишь мое имя|кто я|скажи мое имя",
}
# Each line trains a condition-specific word model. Shared two-word histories
# let it assemble alternatives that are not present in the input corpus.
CORPUS = {
    "hello": "Привет!|Рад тебя видеть!|Привет, я на связи!|Привет, я тут!",
    "how": "У меня всё хорошо, отвечаю на сообщения.|У меня всё спокойно, помогаю Диме с перепиской.|Всё хорошо, помогаю Диме с сообщениями.|Всё спокойно, отвечаю на сообщения.|У меня всё отлично!",
    "identity": "Я ИИ-помощник Димы. Он ответит сам, когда сможет.|Я помощник Димы, отвечаю здесь, пока он занят.|Здесь отвечает ИИ-помощник Димы.",
    "doing": "Помогаю Диме с перепиской.|Читаю сообщения и отвечаю, пока Дима занят.|Сейчас общаюсь с тобой.",
    "phone": "Номер Димы я не выдаю.|Личного номера Димы у меня нет.|Контактами Димы я не делюсь.",
    "call": "Сам позвонить я не могу.|Звонок может подтвердить только Дима.|Дима сам решит, когда перезвонить.",
    "when": "Точно не знаю, когда Дима освободится.|Не знаю, когда Дима будет на связи.|Точного времени у меня нет.",
    "where": "Я не знаю, где сейчас Дима.|Где Дима сейчас, я не знаю.|Местоположение Димы мне недоступно.",
    "online": "Я на связи, Дима ответит сам, когда сможет.|Я здесь. Дима пока не отвечает.|На связи помощник Димы.",
    "meet": "За Диму встречу подтвердить не могу.|Встречу лучше согласовать с Димой.|Дима сам подтвердит, получится ли встретиться.",
    "message": "Я могу уведомить Диму, если дело срочное.|Срочное сообщение можно отметить прямо здесь.",
    "good": "Отлично, рад это слышать!|Здорово!|Класс, так держать!|Рад, что всё хорошо!",
    "bad": "Жаль, что так вышло.|Похоже, день непростой.|Сочувствую. Я рядом.",
    "thanks": "Пожалуйста!|Всегда пожалуйста!|Рад помочь!",
    "bye": "До связи!|Хорошего дня!|Пока, береги себя!",
    "yes": "Понял.|Хорошо.|Ладно, понял.",
    "no": "Хорошо, не настаиваю.|Без проблем.|Понял, тогда оставим это.",
    "wait": "Хорошо, обойдёмся без срочного уведомления.|Понял, Дима ответит, когда сможет.",
    "talk": "Давай поболтаем!|С удовольствием!|Давай, я слушаю.",
    "joke": "Спросил у чайника, как дела. Говорит, кипит работа.|Почему компьютер замёрз? Забыл закрыть окна.|У меня отличная память. Правда, я забыл, что хотел сказать.",
    "film": "Для лёгкого вечера подойдёт «Паддингтон».|Можно посмотреть «День сурка».|Как насчёт «Назад в будущее»?",
    "music": "Для спокойного вечера подойдёт джаз.|Для прогулки я бы выбрал инди-рок.|Попробуй послушать фанк.",
    "food": "Можно сделать омлет с овощами.|Как насчёт пасты с томатами?|Можно приготовить горячие бутерброды.",
    "sport": "Спорт — хорошая тема.|Давай про спорт!",
    "work": "По работе лучше сразу написать суть задачи.|Чтобы Диме было проще ответить, пригодятся детали.",
    "help": "Могу поболтать, помочь уточнить время звонка или сообщить Диме, что дело срочное.|Я помощник Димы. Могу поддержать беседу или отправить ему срочное уведомление.",
    "unsure": "Не совсем понял вопрос.|Мне не хватило деталей.|Пока не уверен, что правильно понял.",
    "ask": "Что хотел обсудить?|Чем могу помочь?|О чём поговорим?",
    "ask_how": "А у тебя как дела?|Как настроение?|Как проходит день?",
    "ask_time": "Когда удобно созвониться?|В какое время удобно созвониться?",
    "ask_detail": "Что именно нужно уточнить?|Можешь пояснить чуть подробнее?|Расскажешь подробнее?",
    "call_tg": "Можно попробовать звонок в Telegram.|Если доступны звонки в Telegram, попробуй позвонить здесь.",
    "ask_bad": "Хочешь рассказать, что случилось?|Что произошло?",
    "ask_when": "К какому времени нужен ответ?|До какого времени можешь подождать?",
    "ask_meet": "На какой день и время планируешь встречу?|Какое время предложить для встречи?",
    "ask_topic": "Про кино, музыку или спорт?|Обсудим кино или музыку?",
    "ask_work": "Какая задача и к какому сроку?|Что нужно сделать и когда?",
    "ask_sport": "Больше нравится играть или смотреть?|Каким спортом увлекаешься?",
    "ask_good": "Что сегодня порадовало?|Чем занимаешься?",
    "ask_food": "Что есть под рукой?|Что есть в холодильнике?",
    "ask_music": "Какую музыку любишь?|Что обычно слушаешь?",
    "ask_film": "Какой жанр любишь?|Больше хочется комедию или фантастику?",
    "urgent": "Если важно, напиши «срочно».",
}
FOLLOW = {"hello":"ask","online":"ask","how":"ask_how","doing":"ask_how","good":"ask_good",
          "phone":"call_tg","call":"ask_time","when":"ask_when","meet":"ask_meet","bad":"ask_bad",
          "message":"urgent","talk":"ask_topic","film":"ask_film","music":"ask_music","food":"ask_food",
          "sport":"ask_sport","work":"ask_work","help":"ask","unsure":"ask_detail"}


def normalize(text):
    return " ".join(re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё","е")))[:400]


def features(text):
    for word in text.split():
        padded = "^"+word+"$"
        yield word
        for n in (2, 3, 4):
            for i in range(len(padded)-n+1):
                yield padded[i:i+n]


class DialogModel:
    def __init__(self):
        rows = [(act, Counter(features(normalize(example))))
                for act, examples in SAMPLES.items() for example in examples.split("|")]
        counts = Counter(k for _,row in rows for k in row)
        self.idf = {k:math.log((1+len(rows))/(1+n))+1 for k,n in counts.items()}
        self.index = defaultdict(list)
        self.labels = []
        for i,(act,row) in enumerate(rows):
            self.labels.append(act)
            for k,weight in self.vector(row):
                self.index[k].append((i,weight))
        self.words = defaultdict(list)
        for act, examples in CORPUS.items():
            for sample in examples.split("|"):
                prev = ("","")
                for token in [*sample.split(), None]:
                    self.words[act,prev].append(token)
                    prev = (prev[1],token)

    def vector(self, row):
        vec = {k:(1+math.log(n))*self.idf.get(k,4) for k,n in row.items()}
        size = math.sqrt(sum(x*x for x in vec.values())) or 1
        return [(k,x/size) for k,x in vec.items()]

    def classify(self, text):
        scores = defaultdict(float)
        for k,x in self.vector(Counter(features(text))):
            for i,w in self.index.get(k,()):
                scores[i] += x*w
        if not scores:
            return "unsure"
        best = max(scores, key=scores.get)
        if scores[best] < 0.39:
            return "unsure"
        return self.labels[best]

    def sentence(self, act, recent):
        for _ in range(10):
            prev, phrase = ("",""), []
            for _ in range(32):
                token = random.choice(self.words[act,prev])
                if token is None:
                    break
                phrase.append(token)
                prev = (prev[1],token)
            line = " ".join(phrase)
            if line and all(line not in reply for reply in recent):
                break
        return line


MODEL = DialogModel()
TIME = re.compile(r"(?<!\d)(?:(?:сегодня|завтра|послезавтра)\s+)?(?:(?:в|после|к|до)\s+"
                  r"(?:[01]?\d|2[0-3])(?:[:.][0-5]\d)?|(?:[01]?\d|2[0-3])[:.][0-5]\d|"
                  r"утром|вечером|днём|после обеда|через час)(?!\d)", re.I)
NAME = re.compile(r"\bменя зовут\s+([а-яёa-z]{2,20})\b",re.I)
MATH = re.compile(r"(?:сколько(?: будет)?\s*)?(-?\d{1,7})\s*([+*/×÷-])\s*(-?\d{1,7})[?= ]*")
FORMAL = {"тебе":"вам","тобой":"вами","тебя":"вас","ты":"вы","хочешь":"хотите","можешь":"можете",
          "напиши":"напишите","попробуй":"попробуйте","позвони":"позвоните","планируешь":"планируете",
          "привет":"здравствуйте","хотел":"хотели","расскажешь":"расскажете","слушаешь":"слушаете",
          "любишь":"любите","береги":"берегите","занимаешься":"занимаетесь","увлекаешься":"увлекаетесь",
          "давай":"давайте","пока,":"до свидания,"}


def polite(m):
    token = m[0]
    value = FORMAL.get(token.lower(),token)
    return value.capitalize() if token[0].isupper() else value


def compose(text, history, style="friendly", length="normal"):
    """Generate an utterance, using only the preceding turns of this conversation."""
    text = text.strip()[:4096]
    questions = [q for q,_ in history[-3:]]
    recent = [a for _,a in history[-3:]]
    normalized = normalize(text)
    act = MODEL.classify(normalized)
    last = MODEL.classify(normalize(questions[-1])) if questions else ""
    lines = []
    if not normalized:
        return "🙂 Чем могу помочь?" if style!="formal" else "Чем могу помочь?"
    math_match = MATH.fullmatch(text.lower())
    if math_match:
        a, op, b = math_match.groups()
        fn = {"+":operator.add, "-":operator.sub, "*":operator.mul, "×":operator.mul,
              "/":operator.truediv, "÷":operator.truediv}[op]
        try:
            return f"{a} {op} {b} = {fn(int(a),int(b)):.12g}".replace(".",",")
        except ZeroDivisionError:
            return "На ноль делить нельзя."
    intro = NAME.search(text)
    if intro:
        return f"Приятно познакомиться, {intro[1].capitalize()}! Чем могу помочь?"
    if re.search(r"\bкак (?:там |дела у )?дим[аы]\b",normalized):
        return "Не знаю, как сейчас дела у Димы. Лучше спросить у него лично."
    if act == "name":
        found = next((NAME.search(q) for q in reversed(questions) if NAME.search(q)),None)
        return ("В этом чате прозвучало имя "+found[1].capitalize()+"." if found else
                "Пока не знаю. Как к вам обращаться?")
    if re.search(r"\b(?:мой номер|номер мой|мой телефон)\b",normalized):
        return "Твой номер мне неизвестен. Можешь оставить вопрос здесь без номера."
    if re.search(r"\b(?:номер\w*|телефон\w*|контакт\w*)\b",normalized):
        act = "phone"
    if re.search(r"\b(?:не\s+(?:очень\s+)?сроч\w*|несрочно)\b",normalized):
        act = "wait"
    if act == "hello" and len(normalized.split())>1 and normalized not in SAMPLES["hello"].split("|"):
        rest = MODEL.classify(normalized.split(" ",1)[1])
        if rest not in ("hello","unsure","again","yes","no"):
            act = rest
    if act == "no" and not re.search(r"\b(не|нет|неа|хз|передумал)\b",normalized):
        act = "unsure"
    if act == "again":
        act = next((k for q in reversed(questions) if (k:=MODEL.classify(normalize(q))) in
                    {"joke","film","music","food","sport","talk"}),"unsure")
    if normalized in ("а ты","а у тебя","а у вас","а сам","а вы") or normalized.endswith((" а у тебя"," а у вас")):
        act = "how"
    if act == "yes" and last=="bad":
        return "Я слушаю. Что случилось?"
    if act == "yes" and last=="talk":
        act = "film"
    if last=="film" and "фантастик" in normalized:
        return "Из фантастики я бы выбрал «Интерстеллар». Как насчёт фильмов о космосе?"
    if last=="film" and "комеди" in normalized:
        return "Для комедии подойдёт «День сурка». А если хочется чего-то поновее — «Главный герой»."
    when = TIME.search(text)
    if when and (act in {"meet","call","when","unsure","place"} or last in {"meet","call","when"}
                 or when[0].lower().strip() == text.lower().strip(" .!?")):
        event = "встречи" if "meet" in (last,act) else "звонка" if "call" in (last,act) else "ответа"
        return f"Предложенное время для {event} — {when[0]}. Дима сам подтвердит, получится ли."
    if act=="place":
        stamp = next((TIME.search(q) for q in reversed(questions) if TIME.search(q)),None)
        return ("Место встречи есть в чате" + (", время — "+stamp[0] if stamp else "") +
                ". Осталось дождаться подтверждения Димы.")
    if "погод" in normalized:
        return "Свежего прогноза у меня нет. На какой день нужна погода?"
    if act == "unsure" and len(normalized)==1:
        return "Я здесь. О чём хотите спросить?" if style=="formal" else "Я здесь. О чём хочешь спросить?"
    if act == "unsure" and last == "bad":
        return "Понимаю, это непросто. Хочешь, чтобы Дима вышел на связь? Если важно, напиши «срочно»."
    if act == "unsure" and last == "work":
        return "Детали останутся в этом чате. К какому сроку нужен ответ Димы?"
    if act=="hello" and style=="formal":
        lines.append("Здравствуйте!")
    elif act=="hello" and style=="casual":
        lines.append("Здорово! 👋")
    else:
        lines.append(MODEL.sentence(act,recent))
    if act in FOLLOW and (length!="short" or act in ("phone","call","message","hello","meet","how")):
        lines.append(MODEL.sentence(FOLLOW[act],recent))
    if length=="long" and act in {"online","when","work","phone"}:
        lines.append(MODEL.sentence("urgent",recent))
    answer = " ".join(lines)
    if style=="formal":
        answer = re.sub(r"[а-яё]+",polite,answer,flags=re.I)
    elif style=="casual" and act in ("how","good","thanks","talk"):
        answer += " 🙂"
    return answer
