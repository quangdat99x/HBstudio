"""Kho nội dung thư lớn, ghép ngẫu nhiên theo chủ đề + nhớ những gì đã gửi để không lặp.

Mỗi chủ đề có: tiêu đề (s), câu kể (l), câu hỏi (q), câu trả lời đúng chủ đề (r).
Thư = lời chào + (mở đầu) + 1-2 câu kể + câu hỏi + lời kết + ký tên, nên một chủ đề đã cho hàng nghìn tổ hợp.
Thư trả lời nhận ra chủ đề từ tiêu đề nên trả lời khớp nội dung, không phải câu chung chung.
Lịch sử (output/mail_history.json) dùng chung mọi profile: tiêu đề không lặp trong N thư gần nhất,
thân thư / thư trả lời không bao giờ trùng y hệt trong 5000 lần gần nhất.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from random import Random

from . import config

HISTORY_PATH = config.OUTPUT_DIR / "mail_history.json"
RECENT_SUBJECTS = 120   # tiêu đề không được lặp trong ngần này thư gần nhất
RECENT_TOPICS = 25      # chủ đề không được lặp trong ngần này thư gần nhất
KEEP_HASHES = 5000
_lock = threading.Lock()

# ------------------------------------------------------------------ phần dùng chung
GREETINGS = [
    "Hi,", "Hey,", "Hello,", "Hi there,", "Hey there,", "Morning,", "Good morning,", "Afternoon,",
    "Hey!", "Hi!", "Hello there,", "Hiya,", "Hey you,", "Evening,", "Good afternoon,", "Hey hey,", "",
]
OPENERS = [
    "Hope your week is going okay.", "Hope things are good on your end.", "Hope you had a decent weekend.",
    "Been meaning to write for a few days now.", "Sorry, this has been sitting in my drafts.",
    "Quick one from me.", "Random thought popped into my head this morning.", "Hope the week is treating you well.",
    "Finally getting through my inbox.", "Long day here, but a good one.", "Hope you're not too swamped.",
    "Writing this between two meetings.", "It's been a while, so I figured I'd say hi.", "Hope you're keeping well.",
    "Sitting here with my coffee and thought of you.", "Weather's been all over the place here.",
    "Hope Monday wasn't too rough.", "Almost Friday, thank goodness.", "Short note, I promise.", "", "", "", "",
]
CLOSERS = [
    "No rush at all.", "Let me know when you get a chance.", "Whenever you have a minute.",
    "Talk soon.", "Anyway, that's all from me for now.", "Hope to hear from you soon.",
    "Take your time.", "Just let me know either way.", "Have a good rest of your day.",
    "Enjoy the rest of the week.", "Catch you later.", "Speak soon.", "Hope all is well otherwise.",
    "Happy to chat more whenever.", "Have a great weekend if I don't hear back before then.", "", "",
]
SIGNOFFS = [
    "Thanks!", "Thanks,", "Cheers,", "Cheers!", "Best,", "All the best,", "Take care,", "Talk soon,",
    "See you,", "Later!", "Warmly,", "Thanks so much,", "Many thanks,", "Have a good one,", "Bye for now,",
    "Best wishes,", "Regards,", "Kind regards,", "", "", "",
]
SUBJECT_PREFIX = ["", "", "", "Quick q: ", "Hey, ", "So, ", "Random q: "]  # chỉ ghép vào tiêu đề dạng câu hỏi

REPLY_OPENERS = [
    "Thanks for the note!", "Hey, good to hear from you.", "Ha, perfect timing.", "Thanks for reaching out.",
    "Oh nice, thanks for this.", "Good to hear from you!", "Sorry for the slow reply.", "Just saw this.",
    "Thanks for thinking of me.", "Appreciate you writing.", "Hi! Nice surprise in my inbox.",
    "Thanks, got your message.", "Hey!", "Oh good, I was hoping you'd write.", "Glad you asked.", "", "", "",
]
REPLY_EXTRAS = [
    "Hope the rest of your week goes smoothly.", "Let's catch up properly soon.", "Talk soon!",
    "Say hi to everyone for me.", "I'll keep you posted on my end.", "Speak later.", "Enjoy your evening!",
    "Have a good weekend.", "Thanks again for checking in.", "Let me know if anything changes.",
    "Hope you're doing well otherwise.", "Looking forward to it.", "", "", "", "",
]
GENERIC_REPLIES = [
    "Sounds good to me.", "That works for me, thanks!", "Totally agree with you on that.",
    "Good to know, thanks for the heads up.", "Noted, I'll keep that in mind.", "Oh that's great news.",
    "Makes sense to me.", "Let me think about it and I'll get back to you.", "Yes, happy to help with that.",
    "I was just thinking the same thing.", "Okay, perfect.", "Appreciate it, that's really helpful.",
    "Haha, fair enough.", "Count me in.", "Let's do it.", "That's a good idea actually.",
]

# ------------------------------------------------------------------ chủ đề
TOPICS: list[dict] = [
    {"s": ["That soup recipe", "Soup recipe?", "The recipe you mentioned", "Dinner idea"],
     "l": ["I finally tried making that soup you talked about.", "It turned out better than I expected, though a bit too salty.",
           "I swapped the cream for coconut milk and it still worked.", "The whole house smelled amazing for hours."],
     "q": ["Do you add the herbs at the start or the end?", "Did you use fresh or dried thyme?", "Any tips for making it thicker?"],
     "r": ["I usually add the herbs right at the end, makes a big difference.", "Glad it worked out! Less salt next time and it'll be perfect.",
           "Coconut milk is a great swap, I might try that myself.", "A spoon of flour or a potato helps thicken it."]},
    {"s": ["Coffee sometime?", "Coffee this week", "Grab a coffee?", "Coffee catch-up"],
     "l": ["It's been ages since we sat down properly.", "There's a new café near my place that does great flat whites.",
           "My schedule has finally calmed down a little.", "I could use an excuse to get out of the house."],
     "q": ["Are you free one morning this week?", "Would Thursday or Friday work for you?", "Do you prefer mornings or afternoons?"],
     "r": ["I'd love that, Thursday morning works for me.", "Yes please, I've been meaning to try that place.",
           "Friday is better for me if that's okay.", "Count me in, just tell me the time."]},
    {"s": ["Book recommendation", "Reading anything good?", "Finished that book", "Need something to read"],
     "l": ["I just finished the novel I was reading and now I'm a bit lost.", "I've been trying to read before bed instead of scrolling.",
           "The last book I picked up was way too slow for me.", "I'm in the mood for something light and funny."],
     "q": ["Have you read anything good lately?", "What's the best book you read this year?", "Any non-fiction you'd recommend?"],
     "r": ["I just read a great mystery, I'll send you the title.", "Reading before bed has helped me too, honestly.",
           "I have a short list for you, mostly light stuff.", "Try something short first, it makes it easier to get back into it."]},
    {"s": ["Weekend plans?", "Anything fun this weekend?", "This Saturday", "Weekend"],
     "l": ["I'm hoping to get outside if the weather holds up.", "I have nothing planned for once and it feels great.",
           "I was thinking of checking out the farmers market.", "I need a quiet weekend after the week I've had."],
     "q": ["What are you up to?", "Want to do something together?", "Any good ideas for a lazy Sunday?"],
     "r": ["Nothing big, mostly resting and catching up on chores.", "The farmers market sounds lovely, I might join.",
           "A quiet weekend sounds perfect, I'm doing the same.", "I'm free Sunday afternoon if you want to hang out."]},
    {"s": ["Hiking trail", "Walk this weekend?", "That trail by the lake", "Going for a hike"],
     "l": ["I found a trail about an hour away that looks really nice.", "The leaves are starting to change and it's beautiful out.",
           "My legs are still sore from the last hike, but it was worth it.", "I bought new boots and need to break them in."],
     "q": ["Do you want to come along?", "Have you done any good trails lately?", "Is early morning too early for you?"],
     "r": ["I'm in, early morning is fine with me.", "That sounds great, send me the trail name.",
           "Break those boots in slowly, trust me on that one.", "I did a short loop last week, would happily do another."]},
    {"s": ["Movie night", "Seen anything good?", "Film recommendation", "What to watch"],
     "l": ["I watched a documentary last night that I can't stop thinking about.", "We've been stuck picking something to watch every evening.",
           "I finally saw that film everyone was talking about.", "The cinema near me is doing cheap tickets on Tuesdays."],
     "q": ["Watched anything good recently?", "Do you want to catch a movie next week?", "Are you more into comedies or thrillers lately?"],
     "r": ["Tuesday cinema sounds like a great plan.", "I watched a great comedy last weekend, you'd like it.",
           "We have the same problem every night, ha.", "I've been on a thriller kick lately, happy to share a list."]},
    {"s": ["Garden update", "Tomatoes!", "Plants", "Quick garden question"],
     "l": ["The tomatoes finally started turning red.", "Something has been eating my basil and I can't figure out what.",
           "I repotted everything on the balcony last weekend.", "The herbs are growing faster than I can use them."],
     "q": ["How often do you water yours?", "Have you had trouble with bugs this year?", "Do you want some extra mint?"],
     "r": ["I water every other day unless it's really hot.", "Probably snails, try checking at night.",
           "I'd love some mint, thank you!", "Mine have been slow this year, jealous of yours."]},
    {"s": ["Running again", "Started jogging", "Morning runs", "Fitness check-in"],
     "l": ["I started running again, just short distances for now.", "My knees are complaining but I'm sticking with it.",
           "I signed up for a small 5k next month.", "Mornings are the only time I can fit it in."],
     "q": ["Do you still run?", "Any tips for staying motivated?", "Want to join me one morning?"],
     "r": ["Good for you! Short and steady is the way to go.", "A 5k is a great goal, I might sign up too.",
           "Good shoes made a huge difference for my knees.", "I'd join you, just not before seven please."]},
    {"s": ["Trip photos", "Back from the trip", "We're home", "Holiday recap"],
     "l": ["We got back late last night and I'm still unpacking.", "The trip was lovely, though the flights were a mess.",
           "I took way too many photos, I need to sort through them.", "The food alone made the whole trip worth it."],
     "q": ["Have you been travelling at all?", "Want me to send you some photos?", "Have you ever been there?"],
     "r": ["Welcome back! Please send photos.", "Sounds like a great trip apart from the flights.",
           "I've never been but it's on my list.", "Haven't travelled in ages, living through you."]},
    {"s": ["Travel tips?", "Planning a trip", "Where should I go?", "Holiday ideas"],
     "l": ["I've got a week off coming up and no plans yet.", "I'm thinking somewhere warm and not too far.",
           "Budget is tight this year so I want something simple.", "I'd like somewhere good for walking around."],
     "q": ["Any place you'd recommend?", "Where did you go last time?", "Is it better to book early or last minute?"],
     "r": ["I always book early, it saves a lot.", "I loved the coast last year, I can send details.",
           "Somewhere walkable is the best kind of holiday.", "A simple trip can be the most relaxing one."]},
    {"s": ["Birthday idea", "Gift ideas?", "Present help", "Birthday next week"],
     "l": ["There's a birthday coming up and I'm completely stuck.", "I don't want to just get another gift card.",
           "Last year I left it too late and regretted it.", "I'm thinking of something homemade this time."],
     "q": ["Any ideas for someone who has everything?", "What's the best gift you got recently?", "Is an experience better than a thing?"],
     "r": ["Experiences are always a good bet.", "Homemade is lovely, people really appreciate it.",
           "A nice dinner out never fails.", "Something small and personal usually wins."]},
    {"s": ["New job news", "Some work news", "Big change at work", "Guess what"],
     "l": ["I've accepted a new role and start next month.", "It's a bit scary but I'm mostly excited.",
           "The commute will be shorter which is a nice bonus.", "I'll miss some people at the old place for sure."],
     "q": ["How are things at your work?", "Any advice for the first few weeks?", "Want to celebrate sometime?"],
     "r": ["Congratulations, that's fantastic news!", "Just listen a lot in the first weeks, you'll do great.",
           "A shorter commute is life changing, enjoy it.", "Yes, let's celebrate soon!"]},
    {"s": ["Busy week", "Crazy week", "Finally breathing", "Long week"],
     "l": ["This week has been nonstop from Monday.", "I barely had time to eat lunch most days.",
           "Things should calm down after Thursday.", "I'm looking forward to sleeping in this weekend."],
     "q": ["How's your week been?", "Are things busy on your side too?", "Got anything relaxing planned?"],
     "r": ["Same here, it's been a lot.", "Hang in there, the weekend is close.",
           "Mine was calmer, thankfully.", "Sleep in for me too please."]},
    {"s": ["Laptop advice", "Tech question", "Which laptop?", "Need a new computer"],
     "l": ["My laptop is finally giving up after six years.", "I mostly use it for emails, browsing and some photos.",
           "I don't want to spend a fortune on it.", "Battery life matters more to me than anything else."],
     "q": ["Do you like the one you have?", "Is it worth getting more memory?", "Would you go new or refurbished?"],
     "r": ["Refurbished is a great option for that kind of use.", "I'm happy with mine, battery lasts all day.",
           "More memory is worth it if you keep lots of tabs open.", "Six years is a good run for a laptop!"]},
    {"s": ["Phone recommendations", "New phone?", "Phone question", "Upgrading my phone"],
     "l": ["My phone screen cracked again.", "I'm tempted to upgrade but the prices are wild.",
           "I mostly care about the camera and battery.", "I've had the same model for three years now."],
     "q": ["Are you happy with yours?", "Is it worth fixing the screen instead?", "Do you use a case?"],
     "r": ["Fixing the screen is usually much cheaper.", "I'm happy with mine, the camera is great.",
           "A good case has saved my phone many times.", "Three years is pretty good, maybe hold on a bit longer."]},
    {"s": ["Podcast rec", "Something to listen to", "Podcasts?", "Good listen"],
     "l": ["I've been listening to podcasts on my commute.", "I found a history one that's surprisingly fun.",
           "I need something new for long drives.", "Audiobooks put me to sleep, podcasts don't."],
     "q": ["What do you listen to these days?", "Any good interview shows?", "Do you prefer short or long episodes?"],
     "r": ["I'll send you a couple I love.", "History podcasts are the best for drives.",
           "Short ones for the commute, long ones for weekends.", "I've been stuck on the same show for months."]},
    {"s": ["Music lately", "New album", "Song stuck in my head", "Concert?"],
     "l": ["I've had the same song on repeat all week.", "There's a small concert in town next month.",
           "I rediscovered an old album I loved years ago.", "I've been trying to listen to more new stuff."],
     "q": ["What have you been listening to?", "Want to go to the concert?", "Any new artists I should try?"],
     "r": ["I'd love to go to the concert.", "Send me the song, I need something new.",
           "Old albums hit differently years later.", "I'll put together a short list for you."]},
    {"s": ["Pet update", "The dog", "Cat news", "Our new puppy"],
     "l": ["The puppy chewed through another shoe this morning.", "The cat has decided my keyboard is her bed.",
           "We took the dog to the beach and he loved it.", "Vet visit went fine, all healthy."],
     "q": ["How's your little one doing?", "Any training tips?", "Do you want to come meet them?"],
     "r": ["Ha, classic puppy behaviour.", "Mine does the same with the keyboard.",
           "Glad the vet visit went well!", "I'd love to come meet them."]},
    {"s": ["Moving update", "New place", "Apartment hunting", "Moving soon"],
     "l": ["We've started packing and I can't believe how much stuff we have.", "Found a place that I really like.",
           "The move is set for the end of the month.", "Viewings have been exhausting."],
     "q": ["Any tips for moving day?", "Do you know a good moving company?", "Want to see the new place when we're settled?"],
     "r": ["Label every box, it saves so much time.", "Congrats on the new place!",
           "I'd love to visit once you're settled.", "Pack a box of essentials for the first night."]},
    {"s": ["Home project", "DIY question", "Painting the room", "Fixing things"],
     "l": ["I'm finally painting the spare room this weekend.", "I tried fixing the leaky tap myself.",
           "The shelf I put up is only slightly crooked.", "I have a long list of small repairs to do."],
     "q": ["Have you got a ladder I could borrow?", "Any colour suggestions?", "Did you do yours yourself?"],
     "r": ["Yes, you can borrow the ladder anytime.", "Light grey or a soft green look great.",
           "Slightly crooked shelves have character.", "I did mine myself, it took forever but it was fun."]},
    {"s": ["Cooking question", "Baking disaster", "Bread attempt", "Kitchen experiment"],
     "l": ["I tried baking bread for the first time.", "It came out flat but tasted fine.",
           "I've been cooking more at home to save money.", "I finally used the slow cooker I bought last year."],
     "q": ["What am I doing wrong with the dough?", "Any easy weeknight recipes?", "Do you meal prep?"],
     "r": ["Usually it's the yeast or not enough rising time.", "I meal prep on Sundays, it helps a lot.",
           "Slow cookers are great, chili is the easiest start.", "Flat but tasty still counts as a win."]},
    {"s": ["Restaurant tip", "Dinner spot", "New place in town", "Lunch next week?"],
     "l": ["A new restaurant opened near the station.", "I had the best noodles I've had in a long time.",
           "It's small so you need to book ahead.", "Prices are pretty reasonable too."],
     "q": ["Want to try it together?", "Have you been yet?", "Do you know any other good spots nearby?"],
     "r": ["I'd love to try it, book us a table.", "Haven't been yet, it's on my list.",
           "Great noodles are hard to find, I'm in.", "There's a good place around the corner I can show you."]},
    {"s": ["Course I'm taking", "Learning something new", "Online class", "Studying again"],
     "l": ["I signed up for an online course in the evenings.", "It's harder than I expected but really interesting.",
           "I'm trying to do a little every day.", "I've been learning some basic coding."],
     "q": ["Have you taken any online courses?", "How do you stay consistent with learning?", "Want to study together sometime?"],
     "r": ["A little every day is exactly the right approach.", "Good for you, that's impressive.",
           "I took one last year and loved it.", "Studying together sounds fun, let's try."]},
    {"s": ["Language practice", "Learning Spanish", "Practising my French", "Language app"],
     "l": ["I've kept my language streak going for a month.", "I can finally follow simple conversations.",
           "Pronunciation is still my weak point.", "I watch shows with subtitles to practise."],
     "q": ["Do you speak any other languages?", "Want to practise together?", "Any good apps you like?"],
     "r": ["A month streak is great, keep it up!", "Subtitles helped me a lot too.",
           "I'd happily practise with you.", "Pronunciation takes time, don't worry."]},
    {"s": ["Weather here", "So much rain", "Finally sunny", "Heatwave"],
     "l": ["It has rained every single day this week.", "The sun finally came out this afternoon.",
           "It's been way too hot to sleep properly.", "First frost of the season this morning."],
     "q": ["What's it like where you are?", "Are you staying cool?", "Ready for winter yet?"],
     "r": ["It's been grey here too.", "Sunny here today, finally.", "A fan by the bed saved me.",
           "Not ready for winter at all."]},
    {"s": ["Feeling better", "Health update", "Back on my feet", "Got over the cold"],
     "l": ["I'm finally over the cold that knocked me out last week.", "Still a bit tired but much better.",
           "Lots of tea and sleep did the trick.", "I'm easing back into normal routine."],
     "q": ["How have you been feeling?", "Did you catch it too?", "Any tips to avoid getting sick again?"],
     "r": ["Glad you're feeling better!", "Take it easy for a few more days.",
           "I managed to avoid it so far.", "Vitamin C and sleep, that's my plan."]},
    {"s": ["Volunteering", "Charity run", "Helping out", "Community event"],
     "l": ["I helped out at the local food bank on Saturday.", "There's a community clean-up next weekend.",
           "It felt good to do something useful.", "They're always looking for more volunteers."],
     "q": ["Would you be interested in joining?", "Have you done anything like this?", "Know anyone else who might help?"],
     "r": ["I'd be happy to join next time.", "That's really lovely of you.",
           "I can ask a couple of people.", "Send me the details for the clean-up."]},
    {"s": ["Board game night", "Game night?", "New board game", "Games this Friday"],
     "l": ["I bought a new board game that looks fun.", "We need at least four people to play it properly.",
           "Last game night went way too late.", "I'll make snacks if people come over."],
     "q": ["Are you free Friday evening?", "Do you like strategy games?", "Can you bring anyone?"],
     "r": ["Friday works, I'll bring snacks too.", "I love strategy games, count me in.",
           "I can bring one more person.", "Let's try not to stay up until two this time."]},
    {"s": ["Sports last night", "Did you watch the match?", "Game recap", "What a game"],
     "l": ["What a match last night.", "I couldn't believe that last-minute goal.",
           "I watched it at a pub with some friends.", "The referee had a rough night."],
     "q": ["Did you catch it?", "Want to watch the next one together?", "Who do you think wins the league?"],
     "r": ["I watched it, that ending was crazy.", "Yes, let's watch the next one.",
           "Missed it sadly, just saw the highlights.", "Too early to call, but I'm hopeful."]},
    {"s": ["Photography", "Camera question", "Photo walk", "Took some photos"],
     "l": ["I've been taking my camera out on weekends.", "Golden hour photos have been my favourite.",
           "I'm still learning the manual settings.", "Some shots came out better than I expected."],
     "q": ["Do you still shoot?", "Want to do a photo walk?", "Any editing apps you like?"],
     "r": ["A photo walk sounds perfect.", "Golden hour is the best, isn't it?",
           "Manual settings click after a while, keep going.", "I'd love to see the photos."]},
    {"s": ["Budget tips", "Saving money", "Spending less", "Monthly budget"],
     "l": ["I've started tracking my spending this month.", "Coffee alone was a shocking amount.",
           "I cancelled a couple of subscriptions I never use.", "Cooking at home has helped a lot."],
     "q": ["Do you use any budgeting app?", "Any easy ways you save money?", "How do you avoid impulse buys?"],
     "r": ["I use a simple spreadsheet, nothing fancy.", "Cancelling subscriptions was the easiest win for me.",
           "I wait a day before buying anything non-essential.", "The coffee number shocked me too."]},
    {"s": ["Car trouble", "Car is in the shop", "Mechanic recommendation", "Car question"],
     "l": ["My car made a strange noise on the way home.", "It's in the shop for a couple of days.",
           "I've been taking the bus and it's actually fine.", "Hopefully it's nothing expensive."],
     "q": ["Do you know a good mechanic?", "Have you had issues with yours?", "Could you give me a ride Thursday?"],
     "r": ["I can give you a ride Thursday, no problem.", "I have a good mechanic, I'll send the number.",
           "Fingers crossed it's something small.", "The bus is underrated honestly."]},
    {"s": ["Plans next month", "Calendar check", "Free next month?", "Saving the date"],
     "l": ["Next month is filling up fast already.", "I'm trying to plan a small get-together.",
           "There are a couple of free weekends left.", "I wanted to check before booking anything."],
     "q": ["Which weekends are you free?", "Would the second weekend work?", "Should we invite a few more people?"],
     "r": ["The second weekend works best for me.", "More people sounds fun, sure.",
           "Let me check my calendar and confirm tonight.", "I'm free most weekends except the last one."]},
    {"s": ["Thank you", "Thanks again", "Just wanted to say thanks", "Appreciated it"],
     "l": ["Thanks again for your help the other day.", "It really made things so much easier.",
           "I owe you one for sure.", "I don't think I said thank you properly at the time."],
     "q": ["Can I buy you lunch sometime?", "Is there anything I can help you with?", "How did everything go on your side?"],
     "r": ["Anytime, happy to help.", "No need to thank me, really.",
           "Lunch sounds lovely though.", "It was my pleasure."]},
    {"s": ["Old photos", "Found this", "Throwback", "Memory lane"],
     "l": ["I was cleaning out a drawer and found some old photos.", "We all looked so young.",
           "It brought back a lot of good memories.", "I'd forgotten about that trip completely."],
     "q": ["Do you remember that summer?", "Want me to scan them for you?", "Have you kept in touch with the others?"],
     "r": ["Oh I'd love copies of those.", "I remember that summer so well.",
           "I still talk to a couple of them.", "We really did look young, ha."]},
    {"s": ["Weekend market", "Found a great shop", "Little bookshop", "Antique shop"],
     "l": ["I found a tiny shop full of second-hand books.", "I spent way too long browsing.",
           "Prices were really fair.", "I picked up a couple of things for the house."],
     "q": ["Do you like that kind of place?", "Want to go together sometime?", "Know any other shops like that?"],
     "r": ["I love places like that, let's go.", "Send me the address please.",
           "Browsing too long is the best part.", "I know a similar one across town."]},
    {"s": ["Sleep schedule", "Trying to sleep earlier", "Early mornings", "Bedtime routine"],
     "l": ["I've been trying to go to bed earlier.", "No screens after ten is harder than it sounds.",
           "I actually feel more awake in the mornings now.", "Waking up at six still feels painful."],
     "q": ["What time do you usually sleep?", "Any tips for falling asleep faster?", "Are you a morning person?"],
     "r": ["Reading a book helps me fall asleep.", "Definitely not a morning person, ha.",
           "No screens is the hardest rule for me too.", "Good for you, I need to do the same."]},
    {"s": ["Work from home", "Home office setup", "Remote work", "New desk"],
     "l": ["I finally got a proper desk for working from home.", "My back is already thanking me.",
           "Some days I miss the office chatter.", "I try to go for a walk at lunch to break up the day."],
     "q": ["Do you work from home much?", "Any setup tips?", "Do you prefer home or office?"],
     "r": ["A good chair makes all the difference.", "Lunch walks are a great habit.",
           "I'm hybrid, which suits me well.", "I miss the office chatter too sometimes."]},
    {"s": ["Quick favour", "Small favour", "Could you help?", "A little help"],
     "l": ["I need a second opinion on something small.", "It's nothing complicated, I promise.",
           "I'd really value your thoughts.", "Totally fine if you're too busy."],
     "q": ["Could I call you for five minutes this week?", "Would you mind taking a look?", "Are you around tomorrow?"],
     "r": ["Of course, happy to help.", "Sure, call me anytime after five.",
           "Send it over and I'll take a look.", "I'm around tomorrow afternoon."]},
    {"s": ["Following up", "Circling back", "Just checking", "Any news?"],
     "l": ["Just following up on what we talked about last week.", "No pressure, I know you've been busy.",
           "I wanted to make sure it didn't get lost.", "Things have moved a bit on my side."],
     "q": ["Any update on your end?", "Did you get a chance to think about it?", "Should we set up a quick call?"],
     "r": ["Thanks for the nudge, I'll get back to you by Friday.", "Still thinking about it, sorry for the delay.",
           "A quick call would be great.", "Good timing, I was about to write to you."]},
    {"s": ["Long time no talk", "Been too long", "Hello stranger", "Catching up"],
     "l": ["I realised we haven't talked in months.", "Life has been a whirlwind lately.",
           "I saw something that reminded me of you.", "I'd love to hear what's new with you."],
     "q": ["How have you been?", "What's new in your world?", "Want to call this weekend?"],
     "r": ["So good to hear from you!", "It really has been too long.",
           "A call this weekend sounds great.", "Lots of news, I'll fill you in."]},
    {"s": ["Tea or coffee", "Tried a new tea", "Coffee beans", "Morning drink"],
     "l": ["I switched to tea in the afternoons.", "I bought some fancy coffee beans and I'm hooked.",
           "Turns out I've been brewing it wrong for years.", "I'm trying to cut down on caffeine a bit."],
     "q": ["Are you a tea or coffee person?", "Any brand you'd recommend?", "How many cups do you have a day?"],
     "r": ["Coffee in the morning, tea after lunch.", "Too many cups, honestly.",
           "Fancy beans are a dangerous hobby, ha.", "Cutting down is hard, good luck."]},
    {"s": ["Gym routine", "Yoga class", "Stretching", "Workout buddy?"],
     "l": ["I've started going to a beginner yoga class.", "I'm so much less flexible than I thought.",
           "Having a class booked keeps me accountable.", "My shoulders already feel better."],
     "q": ["Do you do any exercise classes?", "Want to come with me one week?", "Any stretches you'd recommend?"],
     "r": ["I'd try a class with you.", "Flexibility comes slowly, stick with it.",
           "Booked classes are the only way I go too.", "Glad your shoulders feel better."]},
    {"s": ["Cleaning out", "Decluttering", "Spring clean", "Too much stuff"],
     "l": ["I spent the whole weekend decluttering.", "I filled four bags for the charity shop.",
           "The closet finally closes properly.", "It feels so much calmer at home now."],
     "q": ["Do you need anything before I give it away?", "Have you tried decluttering?", "Any tips for keeping it tidy?"],
     "r": ["Four bags, impressive!", "I need to do the same honestly.",
           "One in, one out is my rule.", "Calmer home is the best feeling."]},
    {"s": ["Kids and school", "School term", "Busy school week", "School stuff"],
     "l": ["The new school term started and mornings are chaos.", "Homework has gotten a lot harder.",
           "We're finally getting back into a routine.", "Parent evening is next week."],
     "q": ["How are your mornings going?", "Any tips for school routines?", "Are you going to the parent evening?"],
     "r": ["Mornings are chaos here too.", "Laying out clothes the night before helps us.",
           "Routines take a couple of weeks to settle.", "Yes, I'll be there."]},
    {"s": ["Wedding plans", "Got an invitation", "Wedding next month", "What to wear"],
     "l": ["I got an invitation to a wedding next month.", "I have absolutely nothing to wear.",
           "It's outdoors so the weather could be tricky.", "It should be a really fun day."],
     "q": ["Are you going too?", "Any outfit ideas?", "Should we share a ride?"],
     "r": ["Yes I'm going, let's share a ride.", "Something light with a jacket would be perfect.",
           "Outdoor weddings are lovely if the weather holds.", "I'm in the same outfit crisis."]},
    {"s": ["Bike repair", "Cycling", "New bike", "Bike ride"],
     "l": ["I got my old bike fixed up.", "I've been cycling to work twice a week.",
           "The hills on the way home are brutal.", "It's so much faster than the bus."],
     "q": ["Do you still cycle?", "Want to ride together on the weekend?", "Know a good bike shop?"],
     "r": ["A weekend ride sounds great.", "The hills get easier, promise.",
           "There's a great shop near the park.", "Cycling to work is such a good habit."]},
    {"s": ["Concert tickets", "Show next week", "Theatre", "Tickets"],
     "l": ["I managed to get two tickets to the show next week.", "The seats are actually pretty good.",
           "I've wanted to see it for ages.", "It starts at half seven."],
     "q": ["Do you want the other ticket?", "Are you free Wednesday evening?", "Want to grab food before?"],
     "r": ["Yes! I'd love the ticket.", "Wednesday works, let's eat before.",
           "That's so kind, thank you.", "I've wanted to see it too."]},
    {"s": ["Quick update", "Small update", "News from me", "Life update"],
     "l": ["Things have been pretty steady here.", "Work is fine, home is fine, nothing dramatic.",
           "I've been trying to keep weekends free.", "Slowly getting through my to-do list."],
     "q": ["How are things with you?", "Anything new on your side?", "When are you free to talk?"],
     "r": ["Steady is good, glad to hear it.", "All fine here too.",
           "Keeping weekends free is a great idea.", "I'm free most evenings this week."]},
    {"s": ["Recipe swap", "Easy dinner", "What's for dinner", "Dinner rut"],
     "l": ["I'm stuck in a dinner rut.", "We've had pasta three times this week.",
           "I want something quick but healthy.", "I've been trying more vegetarian meals."],
     "q": ["What are you cooking these days?", "Any go-to quick meals?", "Want to swap recipes?"],
     "r": ["Stir fry is my quick go-to.", "Recipe swap sounds great.",
           "Pasta three times is totally acceptable.", "I'll send you a couple of veggie ones."]},
    {"s": ["Article I read", "Interesting read", "Saw this today", "Thought you'd like this"],
     "l": ["I read an article this morning that made me think of you.", "It was about how small habits add up over time.",
           "Some of it was obvious, some really surprising.", "I can't stop thinking about one part of it."],
     "q": ["Have you read anything like that?", "Do you agree with that idea?", "Want me to send it?"],
     "r": ["Please send it, sounds interesting.", "Small habits really do add up.",
           "I read something similar last month.", "I think I agree, mostly."]},
    {"s": ["Neighbourhood news", "On our street", "New neighbours", "Local news"],
     "l": ["New neighbours moved in next door.", "They seem really friendly.",
           "The street fair is coming back this year.", "The bakery on the corner finally reopened."],
     "q": ["Have you met yours yet?", "Are you going to the street fair?", "Have you tried the bakery?"],
     "r": ["Friendly neighbours are a gift.", "I'll definitely go to the fair.",
           "The bakery is amazing, try the croissants.", "Haven't met ours properly yet."]},
    {"s": ["Productivity", "To-do lists", "Getting organised", "Planner"],
     "l": ["I bought a paper planner to get organised.", "Writing things down really helps me.",
           "I still forget to check it half the time.", "My to-do list keeps getting longer."],
     "q": ["How do you keep track of things?", "Paper or app?", "Any tricks for not procrastinating?"],
     "r": ["Paper for me, every time.", "I use an app but I like the idea of paper.",
           "Start with the smallest task, it helps.", "My list is endless too."]},
    {"s": ["Weekend away", "Short getaway", "Cabin trip", "Day trip"],
     "l": ["We're thinking of a short getaway next month.", "Just two nights somewhere quiet.",
           "Somewhere with no phone signal would be ideal.", "I found a cabin that looks lovely."],
     "q": ["Have you done anything like that?", "Would you want to come along?", "Any places you'd recommend?"],
     "r": ["A cabin sounds dreamy.", "I'd love to come if there's room.",
           "No signal sounds like heaven right now.", "I know a nice spot by the lake."]},
    {"s": ["Snow!", "Winter plans", "Cold weekend", "Holiday season"],
     "l": ["It snowed a little this morning.", "The holiday season is sneaking up on me.",
           "I've already started a list of things to do.", "I love this time of year, despite the cold."],
     "q": ["Any plans for the holidays?", "Are you travelling this year?", "Want to meet up before then?"],
     "r": ["Staying home this year, nice and quiet.", "Let's meet up before things get busy.",
           "Snow already? Lucky you.", "I love this time of year too."]},
    {"s": ["Lunch break", "Lunch spot", "Lunch tomorrow?", "Midday walk"],
     "l": ["I've been taking proper lunch breaks lately.", "There's a nice park near work.",
           "It really helps in the afternoons.", "I usually bring something from home."],
     "q": ["Do you want to have lunch tomorrow?", "Do you take proper breaks?", "Any good lunch spots near you?"],
     "r": ["Lunch tomorrow works for me.", "I'm bad at breaks, need to improve.",
           "Park lunches are the best.", "There's a good sandwich place near me."]},
    {"s": ["Craft project", "Knitting", "Drawing again", "Hobby time"],
     "l": ["I picked up drawing again after years.", "My first attempts were pretty rough.",
           "It's really relaxing in the evenings.", "I'm thinking of trying watercolours next."],
     "q": ["Do you have a hobby like that?", "Any beginner tips?", "Want to try a class together?"],
     "r": ["Watercolours are so fun, go for it.", "A class together would be great.",
           "Rough first attempts are part of it.", "I've been knitting, same relaxing feeling."]},
    {"s": ["Your advice", "Need your opinion", "What would you do?", "Bit of advice"],
     "l": ["I'm trying to decide between two options and can't pick.", "Both have good and bad sides.",
           "I keep going back and forth.", "You always have a clear head about these things."],
     "q": ["Could we talk it through?", "How do you usually decide?", "Do you have time this week?"],
     "r": ["Happy to talk it through.", "I usually write a pros and cons list.",
           "I'm free Wednesday evening.", "Go with your gut, it's usually right."]},
]

_SUBJ_INDEX = {s.lower(): i for i, t in enumerate(TOPICS) for s in t["s"]}


# ------------------------------------------------------------------ lịch sử chống lặp
def _load() -> dict:
    try:
        return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"subjects": [], "topics": [], "hashes": []}


def _save(h: dict) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    h["subjects"] = h["subjects"][-RECENT_SUBJECTS:]
    h["topics"] = h["topics"][-RECENT_TOPICS:]
    h["hashes"] = h["hashes"][-KEEP_HASHES:]
    HISTORY_PATH.write_text(json.dumps(h, ensure_ascii=False), encoding="utf-8")


def _fp(text: str) -> str:
    return hashlib.sha1(re.sub(r"\W+", " ", text.lower()).strip().encode()).hexdigest()[:16]


def seen(text: str) -> bool:
    with _lock:
        return _fp(text) in _load()["hashes"]


def remember(subject: str = "", body: str = "", topic: int | None = None) -> None:
    """Ghi lại thư vừa dùng (cả thư AI viết) để lần sau tránh."""
    with _lock:
        h = _load()
        if subject:
            h["subjects"].append(base_subject(subject))
        if topic is not None:
            h["topics"].append(topic)
        if body:
            h["hashes"].append(_fp(body))
        _save(h)


def recent_subjects() -> list[str]:
    with _lock:
        return list(_load()["subjects"])


# ------------------------------------------------------------------ ghép thư
def base_subject(subject: str) -> str:
    s = re.sub(r"^\s*((re|fwd?|aw)\s*:\s*)+", "", subject.strip(), flags=re.I)
    for p in SUBJECT_PREFIX:
        if p and s.lower().startswith(p.lower()):
            s = s[len(p):]
    return s.strip().lower()


def topic_of(subject: str) -> int | None:
    return _SUBJ_INDEX.get(base_subject(subject))


def _join(parts: list[str], sep: str = " ") -> str:
    return sep.join(p for p in parts if p)


def _body(rng: Random, t: dict) -> str:
    idx = sorted(rng.sample(range(len(t["l"])), rng.choice([1, 2, 2, 3])))  # giữ đúng thứ tự câu kể
    lines = [t["l"][k] for k in idx]
    middle = _join([rng.choice(OPENERS)] + lines + [rng.choice(t["q"])])
    if rng.random() < 0.35:  # đôi khi tách đoạn cho tự nhiên
        cut = middle.rfind(". ", 0, len(middle) - 5)
        if cut > 0:
            middle = middle[:cut + 1] + "\n\n" + middle[cut + 2:]
    closer, sign = rng.choice(CLOSERS), rng.choice(SIGNOFFS)
    return _join([rng.choice(GREETINGS), middle, closer, sign], "\n\n")


def _subject(rng: Random, t: dict) -> str:
    s = rng.choice(t["s"])
    p = rng.choice(SUBJECT_PREFIX)
    if p and s.endswith("?"):
        s = p + s[0].lower() + s[1:]
    if rng.random() < 0.15:
        s = s.lower()
    return s


def make_mail(rng: Random) -> tuple[str, str, int]:
    """Trả về (tiêu đề, thân thư, chỉ số chủ đề) chưa từng dùng gần đây."""
    with _lock:
        h = _load()
    bad_topics, bad_subj, bad_hash = set(h["topics"]), set(h["subjects"]), set(h["hashes"])
    topics = [i for i in range(len(TOPICS)) if i not in bad_topics] or list(range(len(TOPICS)))
    for _ in range(200):
        i = rng.choice(topics)
        t = TOPICS[i]
        subj = _subject(rng, t)
        if base_subject(subj) in bad_subj:
            continue
        body = _body(rng, t)
        if _fp(body) not in bad_hash:
            return subj, body, i
    i = rng.choice(topics)
    return _subject(rng, TOPICS[i]), _body(rng, TOPICS[i]), i


def make_reply(rng: Random, subject: str) -> str:
    """Thư trả lời khớp chủ đề nếu nhận ra tiêu đề, không thì dùng câu chung. Không trùng lần nào gần đây."""
    i = topic_of(subject)
    with _lock:
        bad = set(_load()["hashes"])
    for _ in range(100):
        core = rng.sample(TOPICS[i]["r"], rng.choice([1, 1, 2])) if i is not None else [rng.choice(GENERIC_REPLIES)]
        text = _join([rng.choice(REPLY_OPENERS)] + core + [rng.choice(REPLY_EXTRAS)])
        if rng.random() < 0.4:
            text = _join([text, rng.choice(SIGNOFFS)], "\n\n")
        if _fp(text) not in bad:
            return text
    return text


def ai_hint(rng: Random) -> tuple[str, int]:
    """Chủ đề + giọng ngẫu nhiên để nhét vào prompt AI, tránh AI viết mãi một thư."""
    i = rng.choice(range(len(TOPICS)))
    t = TOPICS[i]
    tone = rng.choice(["warm", "upbeat", "laid-back", "a bit tired but friendly", "chatty", "brief and direct",
                       "slightly apologetic for the late message", "excited"])
    angle = rng.choice(t["l"] + t["q"])
    return (f"Topic: {t['s'][0].lower()} (for example: \"{angle}\"). Tone: {tone}. "
            f"Length: {rng.choice(['2', '3', '3 to 4', '4 to 5'])} sentences."), i
