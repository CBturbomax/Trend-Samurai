"""전용 커뮤니티 글을 IP(작품)별로 나눠 세기 위한 사전. 제목+본문에서 찾음(한 글이 여러 IP면 각각 셈)."""
import re

_B = r"(?<![a-z0-9])"   # 단어 앞 경계
_E = r"(?![a-z0-9])"


def _rx(words):
    return re.compile("|".join(_B + w + _E for w in words))


BLOKEES = [
    ("트랜스포머", _rx([r"transformers?", r"optimus", r"megatron", r"bumblebee", r"starscream", r"soundwave", r"devastator",
                     r"unicron", r"galvatron", r"grimlock", r"dinobots?", r"autobots?", r"decepticons?", r"nemesis prime",
                     r"ultra magnus", r"rodimus", r"hot ?rod", r"ironhide", r"ratchet", r"shockwave", r"cybertron(ian)?",
                     r"beast wars", r"arcee", r"sideswipe", r"sunstreaker", r"wheeljack", r"prowl", r"bluestreak", r"jazz",
                     r"mirage", r"cliffjumper", r"blaster", r"perceptor", r"skywarp", r"thundercracker", r"ravage",
                     r"laserbeak", r"blitzwing", r"astrotrain", r"scorponok", r"fortress maximus", r"metroplex",
                     r"trypticon", r"omega supreme", r"jetfire", r"skyfire", r"optimus primal", r"rhinox", r"cheetor",
                     r"rattrap", r"tarantulas", r"blackarachnia", r"waspinator", r"predaking", r"superion", r"bruticus",
                     r"menasor", r"motormaster", r"ricochet", r"springer", r"blurr", r"cyclonus", r"sharkticons?",
                     r"alpha trion", r"sentinel prime", r"orion pax", r"d-16", r"b-127", r"warpath", r"swoop", r"slag",
                     r"sludge", r"snarl", r"defenders?", r"g1", r"volcanicus", r"megatronus", r"prima", r"the fallen", r"primes?",
                     r"logos prime", r"transform", r"seekers?", r"combiners?", r"astrotrain\w*", r"cross[- ]?dimensions?", r"bayverse", r"rise of the beasts", r"ironhide", r"elita"])),
    ("마블", _rx([r"marvel", r"spider[- ]?(man|men|verse|people|gwen)", r"spidey", r"miles morales", r"venom\w*", r"carnage", r"dare ?devil",
                r"iron ?man", r"hulk", r"thor", r"loki", r"captain america", r"avengers?", r"x-?men", r"wolverine",
                r"deadpool", r"black panther", r"thanos", r"groot", r"rocket raccoon", r"guardians of the galaxy",
                r"doctor strange", r"dr\.? strange", r"ant-?man", r"war machine", r"scarlet witch", r"black widow",
                r"hawkeye", r"magneto", r"gambit", r"moon knight", r"ghost rider", r"punisher", r"daredevil",
                r"fantastic four", r"(dr\.?|doctor) doom", r"🕷", r"🕸", r"silver surfer", r"galactus", r"ultron"])),
    ("Wheels", _rx([r"wheels"])),
    ("스타워즈", _rx([r"star ?wars", r"mandalorian", r"mando", r"grogu", r"baby yoda", r"yoda", r"darth", r"vader",
                  r"stormtroopers?", r"clone troopers?", r"jedi", r"sith", r"boba fett", r"kylo", r"skywalker", r"x-wing",
                  r"tie fighter", r"death star", r"r2-?d2", r"c-?3po", r"bb-8", r"chewbacca", r"chewie", r"ahsoka",
                  r"obi-?wan", r"anakin", r"clones?", r"lightsabers?", r"at-at", r"at-st"])),
    ("DC", _rx([r"dc", r"batman", r"superman", r"joker", r"wonder woman", r"justice league", r"aquaman", r"the flash",
              r"green lantern", r"harley quinn", r"nightwing", r"catwoman", r"darkseid", r"shazam", r"batmobile", r"gotham"])),
    ("에반게리온", _rx([r"evangelion", r"eva", r"eva[- ]?(unit|0\d)", r"unit[- ]?0[0-9]", r"asuka", r"shinji", r"rei ayanami"])),
    ("울트라맨", _rx([r"ultra ?man", r"ultra ?seven", r"tiga", r"zetton", r"baltan", r"belial"])),
    ("하츠네 미쿠", _rx([r"miku", r"hatsune", r"vocaloid"])),
    ("그 외 IP", _rx([r"mega ?man", r"rockman", r"gundam", r"godzilla", r"pok[eé]mon", r"pikachu", r"sonic", r"tmnt",
                    r"ninja turtles?", r"power rangers?", r"megazord", r"voltron", r"macross", r"mazinger", r"getter",
                    r"dragon ?ball", r"goku", r"naruto", r"one piece", r"luffy", r"digimon", r"kamen rider",
                    r"ghostbusters", r"jurassic", r"sanrio", r"hello kitty", r"disney", r"pixar", r"toy story",
                    r"zoids", r"minions?", r"despicable", r"tyrannosaurus", r"triceratops", r"t-?rex", r"raptors?", r"dinosaurs?",
                    r"minato", r"saint seiya", r"seiya", r"bronze cloth", r"gold cloth", r"ikki", r"kakashi", r"sasuke", r"gurren", r"code geass", r"pacific rim", r"jaeger", r"ultraman", r"kaiju", r"robotech",
                    r"tokusatsu", r"super sentai", r"mobile suit", r"halo", r"master chief", r"warhammer", r"chainsaw man",
                    r"demon slayer", r"jojo", r"bleach", r"attack on titan", r"spongebob", r"minecraft", r"fortnite"])),
]

IPMAP = {"blokees": BLOKEES}


def classify(sub, text):
    """→ 이 글에 나온 IP 이름 목록(없으면 빈 목록)."""
    t = (text or "").lower()
    return [name for name, rx in IPMAP.get(sub.lower(), []) if rx.search(t)]
