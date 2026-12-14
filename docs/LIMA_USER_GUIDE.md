# Using LIMA: guide for students, Peer Mentors, and LLC staff

Source text for the LIMA how-to document and poster. Replace everything in `[brackets]` before printing. Developer setup is in `LIMA_MENTOR.md`.

**Fill in before printing**

| Placeholder | What to put |
| --- | --- |
| `[LIMA location]` | Where the robot sits, for example the LLC lounge |
| `[LIMA hours]` | When it is turned on and staffed |
| `[Gigi app address]` | The web address of the Gigi app that has the LIMA tab |
| `[Wi-Fi network]` | The Wi-Fi network the robot and phones share (planned: IU Guest; see the tech-team notes, which must be tested first) |
| `[LIMA page QR code]` | Made with `python tools/lima_qr.py` (see the tech-team notes). On a shared network such as IU Guest the robot's address can change, so the code may need reprinting |
| `[Tech contact]` | Who to message when LIMA is not working |
| `[LLC staff contact]` | Who students and mentors can reach for anything LIMA can't help with |

---

## Poster text (students)

**Meet LIMA, your robot peer mentor**

Ask me about study tips, campus resources, and Luddy and LLC events, or do your monthly check-in.

**Two ways to talk**
- **Talk out loud:** hold down the foot pedal and say **"Hi LIMA"**, then let go. I'll ask your name and whether it's your first time or your monthly check-in. Hold the pedal whenever you talk; I'll wait while you think.
- **Type on your phone:** scan the code, type your name, and chat. You can mute my voice.

`[LIMA page QR code]`

**Before we start, I'll tell you what I keep.** Your Peer Mentor or LLC staff read our conversation, then it's deleted from me. Say or type **skip** to pass on a question, or **stop** to end at any time.

**I'm a robot, not a counselor, and no one is watching our chat live.**
If you're in crisis, call or text **988**, or call **911** in an emergency. For counseling, contact **CAPS**, or talk to your Peer Mentor or LLC staff.

`[LIMA location]` · `[LIMA hours]` · Questions: `[LLC staff contact]`

---

## For students

### What LIMA can help with
- Study strategies and exam prep
- Campus resources, for example tutoring, CAPS, the Crimson Cupboard, and advising
- Luddy and LLC events
- Your monthly one-on-one check-in

For personal topics, or anything without an easy answer, LIMA points you to your Peer Mentor or LLC staff. LIMA does not give medical or counseling advice.

### Starting a conversation
Walk up to the robot, hold down the foot pedal, and say **"Hi LIMA"**. You can also scan the QR code next to it to type on your phone, or ask a Peer Mentor to start LIMA for you.

**To type on your phone**
1. Connect to `[Wi-Fi network]`.
2. Scan the QR code.
3. Type your name. Pronouns and IU username are optional; your IU username helps LIMA remember you next time.
4. Choose a check-in and **Type here**. To read instead of listening, tick **Mute LIMA's voice**.
5. Tap **Start check-in**.

**To talk out loud**
- Hold the foot pedal down, say "Hi LIMA", and let go.
- LIMA asks "What is your name?", then "Are you here for the first time, or for your monthly check-in?" (you can also say you have an exam coming up or a question).
- Hold the foot pedal down while you answer, and let go when you're done.
- LIMA only listens while the pedal is down. It waits quietly while you think and doesn't rush you.

### During the check-in
- LIMA first tells you what it keeps and who reads it, then asks if that's OK. If you say no, nothing is kept.
- Say or type **skip** to pass on a question.
- Say or type **stop**, or tap **End check-in**, to finish at any time.
- You can switch between talking and typing at any time.

### What LIMA keeps
- **The conversation:** your Peer Mentor or LLC staff read it. It is deleted from the robot after they review it, or after 14 days, whichever comes first.
- **A few facts you share** (like your classes, major, and hobbies), so LIMA remembers you next time. These are only kept after a Peer Mentor or staff member approves them.
- **Who can read it:** only Peer Mentors and LLC staff who have LIMA accounts.
- To have LIMA forget you, ask your Peer Mentor or LLC staff.

### If you're struggling
If you say something that sounds serious, LIMA gives you resources and flags the conversation for LLC staff. **Staff see the flag when they next check LIMA, not right away.** If you need help now, call or text **988** (Suicide & Crisis Lifeline), or call **911** in an emergency.

---

## For Peer Mentors

### Starting LIMA for a student
Students can start LIMA themselves: hold the foot pedal and say "Hi LIMA" while the robot is idle. To start a specific check-in for them instead:

1. On a laptop, open `[Gigi app address]` in Chrome and connect to the robot (see "Connecting to the robot" below).
2. Open the **LIMA** tab and click **I want to talk with LIMA**.
3. Pick the check-in. The monthly check-in is the default.
4. Choose how the student wants to talk:
   - **Talk out loud:** LIMA starts on the robot. The student holds the foot pedal to speak.
   - **Type on my phone:** a QR code appears. The student scans it on `[Wi-Fi network]`.
5. To end early, click **Stop the check-in**.

### Reviewing check-ins
1. Scan the **Peer Mentors and staff: log in** QR code in the LIMA tab, or open the address under it. Then log in with your LIMA username and password.
2. Open **Check-ins**. Urgent and follow-up check-ins are listed first.
3. Read the conversation.
4. Keep, edit, or untick what LIMA suggests saving to the student's profile.
5. Optionally add a follow-up note. Don't quote the student.
6. Click **Save to profile & delete transcript**. The conversation is deleted from the robot; the date, flag, and your note are kept.

You see your assigned students and students who have no mentor yet. A student's profile appears on the **Students** page as soon as they tell LIMA their name; the facts LIMA suggests (classes, hobbies) are only added after you approve them.

**Use the robot's page, not a copy on a laptop.** Check-ins, profiles, and flags are stored on the robot. Log in through the QR code or the address in the LIMA tab (`http://<robot address>:5080/login`). A LIMA web app started on a laptop (`gigi lima`) has its own, separate test data.

### What the flags mean
| Flag | Example | What to do |
| --- | --- | --- |
| **Urgent** | Talk of self-harm | Follow the LLC's crisis protocol now: `[LLC crisis protocol]` |
| **Follow-up** | Overwhelmed for weeks, stopped going to class | Reach out to the student soon |
| **Note** | Nervous about an exam, a question LIMA couldn't answer | Mention it at your next one-on-one |

**LIMA does not notify anyone by itself.** Flags only appear when someone logs in, so check LIMA `[how often]`.

---

## For LLC staff

### Starting LIMA each day
1. Turn the robot on. After about a minute, its face appears on the screen and LIMA says how to start (hold the pedal and say hi). Bluetooth, the LIMA web page, and the pedal start by themselves; students can walk up or scan the QR code right away.
2. Check that the QR code works: scan it with your phone on `[Wi-Fi network]`. If the page opens, you're done.
3. If the page doesn't open, the robot is probably off Wi-Fi or has a new address:
   1. On a laptop, open `[Gigi app address]` in Chrome and connect (see below).
   2. On the **Console** tab, the Wi-Fi section shows the robot's network and address. If it shows no address, use **Scan Networks** and join `[Wi-Fi network]`.
   3. In the **LIMA** tab, check that the web page is on. Then compare the address under the QR code with the poster. If it changed, put the QR code from the LIMA tab next to the robot, and ask `[Tech contact]` to reprint the poster code.
4. If the LIMA tab shows "No admin account on the robot yet", ask `[Tech contact]`.

### Connecting to the robot
- **Which device:** a laptop with Chrome or an Android phone with Chrome. iPhones can't connect over Bluetooth; they can still use the LIMA web page over Wi-Fi.
- **First time only:** pair the robot in your computer's Bluetooth settings. It appears as **gigi-198**; enter **198420** if asked for a PIN.
- **To connect:** in the Gigi app, open the **Console** tab, click **Connect to Gigi**, and pick **gigi-198**.
- **One connection at a time:** if it says the robot is busy, someone else is connected, so ask them to disconnect. Phones using the LIMA web page don't count; they use Wi-Fi.

### Ending the day
- Turn the robot off, or, if it stays on, connect with the Gigi app and click **Turn web page off** in the LIMA tab so no one can open it overnight.
- Review or assign any check-ins still waiting.

### Managing accounts and students
- **Roles:**
  - **Mentors** see their assigned students and unassigned students.
  - **Staff** see everyone, can assign mentors, and can delete student profiles.
  - **Admins** also manage accounts and can read the audit log.
- Admins add or deactivate accounts on the **Accounts** page. The first admin account is created on the robot by `[Tech contact]`.
- If a student asks LIMA to forget them, staff open the student on the **Students** page and use **Delete profile**.

### When something goes wrong
| Problem | Try this |
| --- | --- |
| The robot isn't in the Bluetooth list | Wait a minute after starting it. Then restart the robot. If it's still missing, contact `[Tech contact]` |
| "Busy" when connecting | Someone else is connected; have them disconnect |
| The phone page won't open | The phone must be on `[Wi-Fi network]`. Check that the web page is on and the QR code matches the address shown in the LIMA tab |
| LIMA doesn't hear the student | The foot pedal must be held down while speaking. If it's unplugged, LIMA listens until the student pauses |
| LIMA says something wrong or worrying | Stop the check-in, note the time, and tell `[Tech contact]` and `[LLC staff contact]` |

---

## For the tech team (not for the poster)
- Create the first admin on the robot: `cd ~/Code/gigi && PYTHONPATH=src .venv/bin/python -m gigi.cli lima-user add <username> --role admin`
- Update the robot: `python tools/lima_bt_update.py --name gigi-198 --once` (see `LIMA_MENTOR.md`).
- **Not ready for real students yet** (see `LIMA_MENTOR.md`, "Before using with real students"):
  - nobody is notified of urgent flags automatically
  - local passwords instead of IU login
  - plain HTTP on the local network
  - the student page trusts the typed name
  - sample event and crisis text still needs LLC review
- **The web page starts at boot** (`web_page.start_on_boot` in `Assets/mentor/mentor_config.json`). The Bluetooth service also starts at boot (`gigi-bluetooth.service`), so the Gigi app is only needed for Wi-Fi changes, check-ins started from the app, and turning the page off.
- **Making the QR codes:** after the robot joins the network, read its address in the Gigi app's LIMA tab, then run `python tools/lima_qr.py --address <robot address>`. Print `data/lima_qr/sheet.html`.
- **Test IU Guest before printing anything.** Students' phones normally use **eduroam**, not IU Guest. A phone on eduroam probably can't reach a robot on IU Guest, and guest networks often block devices from reaching each other at all. The robot's address on IU Guest can also change after a restart. Test with the robot and a phone both on IU Guest, then a phone on eduroam, and ask UITS whether a fixed address is possible.
- **If IU Guest doesn't work, use the robot's own hotspot.** It always uses `10.42.0.1`, so the codes never change. To start it at every boot, set `"hotspot_on_boot": true` under `web_page` in `Assets/mentor/mentor_config.json` (it is off by default), or start it from the Gigi app's Console tab. Run `python tools/lima_qr.py --hotspot` to get a "join LIMA's Wi-Fi" code plus the page codes. Trade-offs:
  - phones have no internet while joined to the hotspot
  - the robot can't be on another Wi-Fi network at the same time
  - the hotspot password ends up on the poster
  - the hotspot failed to start on gigi-198 once before, so test it first
  - SSH over Wi-Fi stops working while it is on; use Bluetooth (`tools/bt_ssh.py`) or join the hotspot from the laptop (`ssh orangepi@10.42.0.1`)
- **Walk-up starts** (`walk_up` in `mentor_config.json`): while the robot is idle, holding the pedal and saying anything starts a check-in. Turn it off with `"enabled": false`. Check the pedal with `sudo PYTHONPATH=src .venv/bin/python -m gigi.perception.push_to_talk` (stop `gigi-bluetooth.service` first).
