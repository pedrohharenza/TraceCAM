Welcome to the fifth episode in a series

where I'm providing updated information

for my DIY PCB tutorial. So, this is

going to be the second part of a larger

topic which I'm covering in this series.

So, if you missed the prior episode

where I go through the problems that I

was facing with my PCB process, then I

highly recommend that you watch that

before you watch this one. In this

episode, I'll be discussing the various

solutions that I've come up with for the

laser burn path and heat management

issues that we've been seeing. So,

anyway, let's get into it.

So, moving on from where we left off in

that last episode, I'd actually already

ruled out using the oval beam's smallest

dimension in flat cam to create the path

as this just results in it taking more

time, more heat being injected into the

job and still gave dimensionally

inaccurate results. But the big

breakthrough came to me when what was a

pretty obvious solution came to mind and

it works like this. Basically, my

laser's burn path is typically about

twice as wide as it is high, around 0.08

mm wide and 0.04 mm high. So, say a

factor of two. So, all we need to do is

scale the original Gerber's height by a

factor of two and then do the isolation

routing on this stretched version using

a clearing path of 0.08 mm. Then, we can

normalize the created geometry by now

dividing it by two. And this should

result in a final isolation routing path

which is the same as if we had been able

to use an ovalshaped isolation tool in

the first place. Really logically it's

as simple as that. And I'm a little bit

embarrassed I didn't think of it sooner

really. But the real problem is how we

practically achieve this. And while I

was thinking of various ways I might be

able to do this outside of Flat Cam. I

also thought it was a good idea to check

if it could actually just be done using

Flat Cam. And the first good piece of

news I got was that I discovered that

the Gerber editor in Flatcom actually

supports scaling with separate scaling

factors for the X and Y planes. So that

immediately solved half the problems.

But the next problem we need to solve is

unscaling that isolated geometry. And

surprisingly, Flat Cam seems to support

that too. Only there was one little

problem. When I tried to use it, I found

out it gave some weird result and

obviously has some bugs. So sadly, it's

not usable. Not to be deterred, I simply

bashed together a junk piece of code

that I wrote, and that allowed me to

manipulate the final G-code and restore

the correct scaling again. I also made

it do some reformatting stuff that I was

originally doing in Notepad, something

that I showed in the tutorial. So, by

combining those two functions together,

overall, it was actually saving me time

to use this tool, not actually adding to

the time that I needed to generate these

files. So this is the method that I use

for creating the final PCB for my

highhat controller. And I use it for

basically every single laser operation.

And overall, it worked really, really

good, making the job much faster to

complete and giving the dimensional

accuracy that I was hoping for. But of

course, the heating issues for pads was

still not solved. So small pads were

still getting too hot or larger pads

just not getting enough heat when I'm

trying to clear them. And it's something

that's only actually made worse now now

that the horizontal pads get cleared

with many more burn passes compared to

the ones that are being cleared

vertically. And that's again something

that's further compounded by the fact

that the horizontal burn moves burn far

far hotter than the vertical ones do.

And that's for the reasons we discussed

in that prior video. So this new burn

path solution is literally the essence

of two steps forward and one step

backwards. Anyway, faced with this

reality, I decided it was time to start

getting a little bit more serious and

start adding some new features to my

junk G-code piece of software that I

wrote and try to work my way through

these remaining problems. The first

thing I added was a way to adaptively

control the amount of heat that was

being injected into the surface based on

the travel direction. Simply meaning

that when traveling horizontally, less

heat would be injected compared to when

traveling vertically. There are actually

two methods to control the amount of

heat. Obviously, the first is that we

can simply just reduce the level of

laser power that we're using. But the

second method available is to increase

the feed speed as this also will result

in less heat being injected into a given

area. So I went ahead and I implemented

the adaptive setting for both the laser

power and the feed speed. And they

fundamentally both work the same way.

For example, for the laser, we now have

a max power setting for when we're

traveling vertically. So when just

traveling vertically, this would be the

power that we use. And then we also have

a separate max power setting for when

traveling horizontally. So when

traveling horizontally, obviously this

would be the power that we use. And then

when we're traveling in a direction

that's not specifically following either

axis, but a mix of the two, then a

proportional combination of both of

these values is used based on the angle

of the travel. So for example, if you're

traveling at 45°, a sum of 50% of both

values would be used. Anyway, I think

it's pretty straightforward to

understand. So it's actually this new

method that I used when making the

double-sided test board that I made

recently. And the results are very

interesting. I think actually it took me

two attempts before I got the settings

dialed in. For the first attempt, I

tried to reduce the power in the

horizontal direction by around about

50%. And I did that by using a

combination of increased speed and using

a lower laser power level. And

interestingly enough, the difference in

the darkness of the burn either

direction had now become barely

noticeable. And I saw that as a sign

that the heat levels were much more

balanced. Now unfortunately with this

first attempt it did result in somewhat

poor etching performance in the

horizontal paths. So clearly I had

reduced the heat in that area too much.

So the next step I did was to actually

increase the laser power a little bit

for those horizontal moves and then that

worked fine. I think there are likely a

number of factors of play here that mean

we can't just simply reduce the power by

50% when we're moving horizontally. But

I think the basic logic of reducing the

power in those moves is actually proven

correct with these tests. I think a

really nice side effect of using this

new method is that now we actually get

to use much faster feed speeds when

moving horizontally. Now, I was a little

bit worried that, you know, running

faster than what I had in the past might

actually introduce some weird artifacts,

but obviously there's a transitional

speed as it turns the corner from the

slower speed to the faster speed. And

from what I've seen in my testing so

far, you don't seem to get any of those

nasty deceleration or acceleration type

artifacts in the in the job itself. So

yeah, this is actually a really good

outcome. I think I'm even using this new

adaptation when I'm making the silk

screen text overlay. And this combined

with being careful to lay as thin as

possible and even as possible UV resin

layout with my new application method

has actually resulted in the cleanest

result that I've ever ever achieved.

Even the tiny 0.8 mm high text elements

looked near perfect. Now unfortunately

it's not all good news. I was still

facing a number of issues, specifically

when it came to pad related work. And

while it was clearly improved, the

smallest pads were still getting too hot

in some specific areas, causing them to

bubble up a bit. I also still had a lot

of trouble getting the solder paste

stencil to cut out correctly, and was

clearly still over burning on some of

those smaller pads. Anyway, at this

stage, I had some good improvements with

the new directional adaptation method,

but it didn't actually turn out to be

the silver bullet that I'd sort of been

hoping for. So, I needed to find a new

tack. And actually, this is where it

starts to get really interesting, I

starts to get really interesting, I think.

So, let's start out by talking about the

path that is taken to actually clear the

pads and a couple of things that I had

identified as important when we're

trying to clear those pads cleanly and

accurately. Number one, I wanted to try

and only use vertical clearing paths

wherever possible. Whereas flat cam

actually uses a mix of vertical and

horizontal paths depending on the width

and height ratio of the pad. Number two,

trying to ensure that the path lines are

always centered to the pad whereas flat

cam sometimes gives a result where the

lines are shifted towards one edge of

the pad or the other. Number three,

minimizing the overlap at the

intersection between the outline path

and the internal clearing lines. And for

this, flat cam actually overlaps those

by 100%. You can actually see where

those lines actually intersect directly

on top of each other. Number four, I

wanted to complete the clearing

operation of the pad in one fell swoop.

And this is something that Flat Cam I

think really gets wrong. They actually

sometimes will partially complete a pad,

even sometimes partially clearing the

internal lines and then we'll go away

and do something else and then come back

and complete it later. And that creates

all sorts of problems including minor

errors and shifts as well as it becomes

pretty difficult to manage the heat when

you're going away and come back halfway

through a pad. Number five, I wanted to

have the ability to tweak the outline

size of the pad with a positive or

negative offset. And actually, this is

something that we can already do within

Flat Cam now, but it's a feature that I

wanted to be able to do within my own

software, too. And beyond improving the

burn path itself, I also wanted to

improve the path of the rapid moves.

Now, one thing that I've already been

doing within the flat cam itself is to

ensure that the burn lines when clearing

a pad are all burnt in the same

direction. This forces a rapid move

between each line, and this gives us a

cooling opportunity. But there was

something new I also wanted to do and

that was to ensure that there was a

decent separation between the start or

end burn point of the outline burn and

those internal clearing burn lines.

Doing this actually removes the

possibility of having a continuous burn

between the outline path and either the

first or the last internal line. And

obviously again this provides another

cooling opportunity. All right. So,

outside of those basic G-code path

issues, we also need a proactive

strategy to absolutely guarantee that

the amount of heat being injected into a

given pad over a given time frame does

not exceed the ability of a given pad's

ability to absorb and dissipate that

heat without getting so hot that it

damages the PCB's underlying substrate.

And to be able to do that, it means that

we absolutely must know the individual

surface area of every single pad. There

is just no way around it really. And

once we know the individual areas for

every single pad, there actually three

different ways that we can affect the

heat for each of those pads. The first

is to use a faster feed speed for the

burn. This is naturally going to result

in less heat over time. The second is to

reduce the actual power level of the

laser itself. And again, less heat over

time. And the third one, but I think

it's a tricky one, is actually slow down

the rapid speed during the internal

moves, such as the moves between each

individual line. And this is going to

result in it taking longer amount of

time to overall clear the pad, but still

with the amount of heat that we're

injecting. So again, we get less heat

over time. Now, ultimately, I decided

not to implement a solution for the

first one, the faster feed speed. And

this is because the pad area adaptation

process will actually be laid on top of

the directional adaptation process,

which will likely already be pushing the

fastest practical feed speed that my CNC

could cope with. However, it is still

possible to use that second one to

reduce the laser power. Though, it is

necessary to cap the lowest laser power

level allowed because once you drop the

laser power level too low, it will

actually just stop fully penetrating the

resin. And we obviously need to avoid

that. And that third method of slowing

down the internal rapid speeds for every

given pad, effectively increasing the

duration of those cooling periods that

we made, well, that method can

definitely be another effective method

to manage those heat levels. So in the

end, basically all this stuff that we

just discussed is what I went ahead and

actually implemented on my software. It

now has a new option to actually

reprocess pad style G-code files and

actually will strip out the pads outline

geometry from the G-code and then

rebuild the geometry, including a

handful of options for the pad clearing

methods. And it also has the option to

increase the number of burn outlines you

want to do, which is specifically

intended for cutting things out like the

paste stencil or the PCB itself. It also

now fairly accurately calculates the

area of what the original pad would have

been. And then this information is used

to drive an adaptation process which can

reduce the laser power level or internal

rabbit speeds or a mix of both for every

single pad individually. Basically, it

works by trying to ensure that all pads

don't exceed a maximum heating level

target that you arbitrarily set. Now,

it's probably important to point out

that to ensure this new pad style

adaptation works somewhat correctly when

you're actually designing your PCB, you

do need to take a little bit of care not

to create pads that have overly huge

tracks attached or have overly huge

spokes attached to your pads. Oversizing

such things will mean that the heating

values will deviate too far from what I

actually calculate, as I'm not really

taking into account any of the heat

sinking effect of things that actually

connect to the pad. Honestly, I think

it's probably going to work fine with

most typical PCB designs without any

special care or design actions, but it

is still something worth keeping in

mind. So, beyond those specific pad

related features that I added, there was

one other thing which I think is

important that I added to my piece of

software that I made, and that was a

feature that would optimize the rapids

movement path. Something that would

ensure that the job completes as quickly

as possible. Actually, I found that when

trying to use this new feature for

processing paths such as etis that are

generated by flat cam, I found that flat

cam already did a pretty good job at

optimizing those movement paths. So,

when you try to use this new feature of

those type of files, often you actually

end up just getting the exact same path

as a result. But when it comes to those

pads, which I'm fully rebuilding, this

optimized travel path option can really

make a big improvement and reduce the

overall job time by quite a notable

amount. Now using candle to have a look

at the outcome of using all these new

features and you can see that the new

burn path looks absolutely amazing. Burn

lines are nicely centered and no longer

intersect with the outline. And for the

most part you can see that the burn

paths are now all vertical except for

the case where the pads are very very

short and wide where a vertical burn

path just doesn't work well. And that is

that sometimes the calculations which

use the width of the laser and the width

of the pad to figure out how many lines

are inside the pad result in an extra

vertical or horizontal burn path being

added. And that's something especially

for these smaller pads that I would

prefer to avoid as it adds more heat

basically. So I solved this the same way

as I solved it in flat cam and that is

just to add a very very tiny negative

offset to the outline of the pads and

that's usually just enough to push the

calculations over the edge and drop that

extra line. And when we talk about heat

uh looking at the heat adaptation map

that I generate I notice most of the

pads reach the targeted heat level just

by adjusting the power level alone.

However, I did notice for these very

tiny short and wide pads that have many

horizontal clearing lines, just reducing

the power line has clearly not been

enough. And we can see here that the

internal rapid speed is also being

reduced to achieve the heating target.

So, we can see how the combination of

those two items can really save the day

there. Now, unfortunately, I haven't

actually had the chance to test the last

couple of improvements that I've added

to these software on an actual PCB yet,

and I expect it's likely I'm going to

probably have to tweak the settings a

bit to get it to work quite well. But as

we now have what I believe are the

necessary tools, I'm about 95% confident

it's going to work and we're finally

going to be able to solve the heating

problem for clearing the pads. Anyway, I

guess it's going to be possible that one

of you out there will know this before I

do. So, if you do do some testing with

this, please let me know your results

and how you get along.

Now, even though I didn't get a chance

to test this new pad related features

with the clearing of pads, I did

actually go ahead and do some tests with

my solder paste stencils. you know,

something that I was also suffering

having those smaller pads getting

really, really overheated and burning

too much. Now, obviously, this is not

exactly the same as clearing resin from

an isolated copper pad. The stencil

material is actually one contiguous

piece of material after all. And this is

actually a little bit more akin to

clearing the copper. However, on a

copper board, you know, it has a great

ability to distribute that heat and stop

the heat from concentrating in a

localized area. Whereas the paper type

materials that I've been using for

stencils clearly have a extremely poor

ability to conduct and distribute heat

and actually causes heat to concentrate

and overburn on some of those smaller

pad cutouts. The end result is that you

get a behavior with stencil burn that is

very similar to clearing resin from an

isolated copper pad. That being a

critical level heat buildup in a

vocalized area causing overburn. Anyway,

it's for that reason that I thought the

pad clearing heat adaptation method

would also work well with the paste

stencil. And after making some effort to

dial in the settings, I actually got

some amazing results with this, except

for one specific area, which I still got

overburn on. So, you can see these tiny

pads where they're all bunched up

together would basically destroy the

little tiny connecting bridges between

them. So, why is that happening when

similarized pads elsewhere seem to burn

just fine? Well, this is where there is

a major difference between an isolated

copper pad and burning into the

contiguous fibrous type materials.

Isolated copper pads have a relatively

poor ability to transmit heat to pads

close by. It's not zero, of course, but

it's typically not enough to make a

notable contribution to the overall heat

level of those pads close by. However,

for the stencil, pads right next to each

other, thanks to my wonderful path

optimization, will in fact contribute a

lot of heat to pads close by. And it's

actually this contributing heat that

causes the heat level in a localized

area to get critical and causes these

bridges to actually burn right through.

Now, the solution is actually stupidly

simple. All that needs to be done is to

purposely deoptimize my overly optimized

travel path that I made and ensure that

a minimal distance is being kept between

each sequential pad that is being

burned. So, of course, I went and

implemented that on my software. I can

now actually set the target distance

between those pads. And after testing

this fix, I actually found the results

are really, really good. They're

actually close to being perfect.

Now, there are actually a couple of

other general things that I add to the

software that I made, and I don't think

it's worthwhile discussing them in this

episode. So, I think we'll just discuss

them as we walk through the actual

software itself, which we're going to be

discussing in the next episode.

All right, that's enough rambling for

this episode. Hopefully, you now have a

good insight to how this development has

gotten to where it has gotten today and

how it all sort of works. In the next

episode, I'm actually going to walk you

through the actual software that I made

so that for any of you out there who

want to give it a try can know how to

use it. Anyway, looking forward to

catching you in the next one. So, I'll

see you then.

Actually, all this development has taken

about 3 months of what has been pretty

grinding work to complete. It's all

developed in Visual Studio 2022 using

.NET Framework 9.0 zero and written in

the language that I am most proficient

in which is actually Visual Basic. Now,

for those of you who don't know and who

probably just balked at hearing the word

basic, Visual Basic has been a top tier

equivalent language in Visual Studio for

well over 10 years now. So if you choose

to write in C or F or Visual Basic, the

final compiled executable file is all

compiled by the exact same intermediate

compiler using the exact same .NET

framework. And therefore, the

fundamental performance and capabilities

that you would get no matter which of

those languages you choose to write in

is all exactly the same. And honestly,

for this type of application, I far

prefer writing in basic over C, as it's

just easier to quickly read and

understand. Well, it is at least for me.

And for the software I made, I am not

dependent on any third party libraries

whatsoever. No plugins, no libraries,

nothing like that. The only thing that I

really depend on are fairly basic

features of the .NET framework itself.

This means that all the G-code

components and geometry components are

all written by me from scratch and are

all included in my source code, which

not only is going to mean it's a lot

easier to manage, but it should also

make it much easier should I ever want

to shift it to some other type of

development platform in the future. Now,

honestly, I did actually end up leaning

a little bit on Google's AI search to

speed up the process of coming up with

snippets of code for some of the

geometry related calculations. And

actually, I found that was pretty useful

given that I have not seriously used my

high school geometry maths for at least

a couple of decades now. So, I'm a

little bit rusty. Anyway, I found that

the Google AI search was surprisingly

useful for that type of thing. And it

beats the hell of having to, you know,

fumble your way through Google search

results only to find answers that are

often not really solving the problem

that I want to solve. Generally, I'm not

a huge fan of AI when it comes to

coding. Though, I do fully understand

why people turn to it at times. I mean,

in a way, it's just an optimized way of

copying and pasting someone else's code

and quickly getting a piece of code that

works, but not really having to

understand how or why it works for the

most part. I mean, sometimes everyone

needs such a quick solution to move

their actual core project forward

quickly. But if this all leads to more

and more people not really bothering how

to learn how to code or exercising and

developing their brains where they

otherwise might have or having the

coding experience that makes them think

and come up with new exciting solutions

then I really do wonder if that's going

to be a great thing for humanity's

progress in general and if we'll just

end up with a less skilled and less

capable and more divided society in

general as a result of it. I guess an

alternate view is that maybe people will

now be developing their brains on even

newer and more complex problems that are

much more important beyond the grinding

out code. Maybe something similar to

what we saw with the coming of the

industrial age or the early computer age

etc etc. But as I'm sure it was for

earlier generations who face similar

degrees of changes, the future remains

really uncertain and it's pretty

difficult to see how things are going to

pan out when we're facing such a major

upheaval. Anyway, let's get back on

topic and one interesting little story

about this development process.

One thing that I actually did spend

about six weeks absolutely grinding to

try to complete was a single geometric

function. A function that you might

think would be pretty easy to implement

at first glance. The function is the

ability to modify a shape by offsetting

its edge by a specified distance while

also taking into account any edge

collisions or any other weird things

that occur by offsetting that edge. Now

the simple way to picture it is actually

rolling a circle with the radius

matching the offset that you require

around the outside or inside edge of a

shape and then keep drawing the line

connecting the points following the

center of that circle. So that's

effectively what you need to do. But

doing this in procedural code works out

to be pretty complex and honestly I was

a little bit lost how to do it well

beyond coming up with that basic concept

which I just outlined. I mean I knew

what I wanted to do. I just didn't

really have any good or easy ideas on

how to do it. So, of course, I reached

out to my new best friend for a quick

snippet of AI generated code. And no

matter how I modified the search terms,

instead of actually providing some

guidance how to proceed or some specific

code examples, Google AI told me that it

was simply a too complex of a problem to

code by yourself and that I should just

use a pre-existing library. Now, as a

part of this original development

approach was not to use third party

plugins or libraries. Obviously, that

answer was really not that useful for

me. Now, of course, I suspected that

using a more code specific AI engine may

actually generate the code I needed, but

honestly, is that really any different

to using a third party library? I mean,

you're still just copying and pasting

some other person's code that's been

stolen by AI. I mean, that's that's

basically what AI is doing anyway. And

on top of all that, we have Google AI

basically telling me it's impossible to

write this own code by myself. And for

me, that's uh pretty much the same as

flashing a red flag to a ball. So yeah,

I thought challenge accepted, Google AI.

Anyway, about four weeks into attempting

to completely code this all by myself

and literally rewriting this code from

scratch multiple times as I kept hitting

dead ends, I was honestly starting to

doubt my ability to pull this one off.

But finally, by the end of the sixth

week of trying, I appeared to be on the

right track. But actually, it was only

in the last couple of days of

development where everything started to

fall into place. And I and I really

started to feel confident about where I

was going with this. Actually, I have

pages and pages of scribbles to prove

it. And for one of the more difficult

geometric problems, which I couldn't

even find any sort of reference to

online for, I actually had to push it

off onto my youngest son, who studies

similar sort of things at university.

Thankfully, he solved me hours of trying

to figure this formula out by myself.

So, finally, I got a little bit of

payback for all those university tuition

fees, I guess. Anyway, I think I finally

got it to work and debug everything. And

it's pretty awesome to have this code

now on hand. And it gave me a good

chance to seriously exercise my brain

for once. And that's probably something

I haven't done for a few years now. And

just in case you didn't notice already,

this tool is actually the key piece

needed to generate the isolation paths

like the ones that we generate in Flat

Cam. So having my own tool on hand now

provides a pathway for me to create code

to generate my own isolation paths in

the future. And having detailed control

of this tool means that I can hopefully

create parts that fit even better with

my PCB process. And you probably might

have also thought, well, why didn't I

just take cues from the original Flat

Cam source code on how to do all of

this? Well, of course, I look at the

Flat Cam source code. And guess what?

All of the core geometry functions that

they use are from a third party library.

So, there was basically nothing in there

in this regard to see really no help at

all. Now, don't get me wrong, there's

actually some pretty smart stuff in the

coding in Flat Cam itself, and some of

it's pretty impressive, I think. But

solving all of the geometry coding was

definitely not a part of that. Actually,

Flat Cam does really depend on a lot of

third party libraries to work. And given

the scale of the work that would have

been required to make every single one

of these libraries from scratch, it's

fully understandable why this is the

case. Sadly, in this current release,

the only place where I use this shape

offset feature is to help me calculate

the size of the pads accurately. And I

also use it for the pad outline offset

feature. And even though that's pretty

important to the overall functionality

of this piece of software, it's

something that is probably well less

than 1% of the overall functionality of

this release. And that's a little bit

disheartening to think about when you

think that it actually took about half

the development time for this whole

project for 1% of the functionality.

Anyway, I guess I just need to look

forward to long-term payoff when I

finally get around to doing the

isolation routing and other stuff in the

future. So, at the end of the day, I

guess you could say that Google AI's

original advice was pretty correct. For

the most part, you're really better off

using a third party existing library for

this thing that I was trying to do. But

I'd also like to say that at the same

time, doing without a third party

library was not impossible or completely

impractical. Well, maybe just barely

practical as I honestly nearly gave up

at one point.