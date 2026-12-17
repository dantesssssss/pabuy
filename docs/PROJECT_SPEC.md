# Project specification

## 1. Purpose

A Telegram bot that keeps personal and shared checklists, so a household (initially two
people) can manage to-do and shopping lists together without a separate app. All
interaction happens in private chats with the bot.

### Goals

- Fast capture: adding an item takes one message.
- One-tap completion: items are ticked and unticked with inline buttons.
- Sharing that just works: one link adds the other person to a list.
- Shared state: everyone sees who completed what, and lists stay current.
- Cheaper shopping: a shopping list shows which of its items are on offer this week at
  the stores its members use.

### Non-goals (for now)

- A web or mobile frontend.
- Use inside group chats.
- Public or large-scale deployment. The design should not prevent growth, but it is not
  optimised for it.

## 2. Users and roles

| Term       | Meaning |
|------------|---------|
| **User**   | A Telegram account that has started the bot (`/start`). The bot only knows users who have done this. |
| **Member** | A user who belongs to a list, with exactly one role in that list. |
| **OWNER**  | The member who created the list. Every list has exactly one owner. |
| **EDITOR** | A member who joined through an invitation. |
| **Admin**  | The person running the bot: the Telegram ID in `ALERT_CHAT_ID`, who also gets the server's alerts. Approves the thank-you phrases users suggest (FR-26) and opens the admin dashboard (FR-27). Not a list role. |

Roles are per list: the same person can own one list and edit another.

### Permission matrix

| Action                                      | OWNER | EDITOR |
|---------------------------------------------|:-----:|:------:|
| View the list and its items                 | ✅    | ✅     |
| Add, remove, complete and uncomplete items  | ✅    | ✅     |
| Rename the list                             | ✅    | ✅     |
| Choose deal search stores, turn it off      | ✅    | ✅     |
| Create an invitation link                   | ✅    | ❌     |
| Remove a member                             | ✅    | ❌     |
| Leave the list                              | ❌ (must delete instead) | ✅ |
| Delete the list                             | ✅    | ❌     |

Creating invitations and removing members count as managing membership, so they are
owner-only, as the requirements state. **Implemented** as the `ensure_can_*` methods of
`ListMember`, which the services call on every action.

## 3. Functional requirements

### 3.1 Personal lists

FR-1 to FR-8 are **implemented**.

- **FR-1** A user can create a list of type `TODO` or `SHOPPING`, with a name (1 to 100
  characters after collapsing whitespace). A user can be a member of at most 30 lists, which
  joining a list checks too.
- **FR-2** A user can see all lists they are a member of, labelled by type, most recently
  changed first, with done/total counts.
- **FR-3** A user can add an item to a list by sending its title. One message may carry
  several items, one per line; blank lines are skipped. Titles are 1 to 200 characters. A
  list holds at most 50 open items; completed items do not count, but unticking one does,
  so it is refused when the list is full.
- **FR-4** A user can remove an item. Removal is permanent.
- **FR-5** A user can mark an item completed, which records who completed it and when.
  Completing an already completed item changes nothing, so the first completer is kept.
- **FR-6** A user can undo completion, which clears who completed it and when.
- **FR-7** A user can view active items and completed items, either separately or with
  completed items marked. Completed items are hidden by default and shown on request; only
  the 20 most recently completed get buttons, the rest stay counted until cleared.
- **FR-7a** A user can clear all completed items of a list at once.
- **FR-8** The owner can delete a list, after confirming, which deletes its items,
  memberships and invitations.

### 3.2 Shared lists

FR-9 to FR-15 are **implemented**.

- **FR-9** The owner can create an invitation for a list, delivered as a Telegram deep link.
- **FR-10** Opening the link and pressing **Start** shows the invitee the list name and lets
  them accept. Accepting makes them an `EDITOR`.
- **FR-11** An invitation expires after 24 hours and can be used once. A list has at most
  10 members.
- **FR-12** All members see the same items and completion state.
- **FR-13** A completed item shows who completed it.
- **FR-14** Changes made by one member become visible to the others: their displayed list is
  refreshed or they are notified. *Implemented* as notices: membership changes (joined,
  left, removed, list deleted) send a notice to the people affected, and item changes and
  renames go to the other members as one message per author and list, updated while the
  author keeps going (TELEGRAM_INTEGRATION.md §7). Each change goes out 2 seconds after it
  is made, so an item ticked and unticked again within them is not reported; unticked
  later, while that message is still updated, the tick is taken out of it again. Open list
  messages are not edited; a member sees the current list when they open it again.
- **FR-15** The owner can remove a member; an editor can leave. Both ask for confirmation.

### 3.3 Telegram interface

- **FR-16** The bot works in private chats only.
- **FR-17** Lists are shown as messages with inline keyboards, one button per item, that
  toggle completion through callback queries. **Implemented.**
- **FR-18** After an action the bot edits the existing list message instead of sending a
  new one wherever possible. **Implemented.** The exception is adding items: the list is
  sent again as a new message, so it appears below the items the user just typed.
- **FR-19** Invitations use `t.me/<bot>?start=<token>` deep links. **Implemented.**

### 3.4 Deal search

Members of a shopping list can see which of its items are on promotion this week at Lidl,
Biedronka, Auchan, Rossmann and Hebe, from the stores' leaflets (gazetki). **Groceries
only**: food, drinks, alcohol, household chemicals, cosmetics and hygiene, baby products
and pet food. Electronics, tools, appliances, kitchenware, clothes, toys, furniture and
decorations are left out, even when they are in the same leaflet.

- **FR-20** Every morning the server reads the stores' new current and upcoming leaflets
  from gazetkowo.pl, has Gemini read the grocery offers off their pages (product, price,
  crossed-out price, promotion, conditions such as a loyalty card, dates), and keeps them
  until they end. A leaflet is read once. **Implemented** (`checklist-bot deals`).
- **FR-21** Any member of a shopping list can turn deal search on and choose one or more of
  the five stores, or turn it off. To-do lists have no deal search. The other members are
  told, as of a rename. **Implemented.**
- **FR-22** A list with deal search shows the best current price on each item that has an
  offer, and a **Deals** screen lists every matching offer with its store, price,
  conditions and last day. Item names in any language match Polish offers. **Implemented.**
  Gemini matches a list's open items with its stores' current offers: every morning after
  the import for the lists that changed, and when someone opens the Deals screen of a list
  that changed since. It names search words for each new item once, the bot finds the
  offers they match, and Gemini picks the right ones among those. When Gemini cannot be asked, the screen says so and shows the deals
  found before. Each user may have lists matched from the bot 20 times a day, to spare the
  server's free Gemini quota; the morning run is not limited.
- **FR-23** When new leaflets bring offers for a list's open items, its members get one
  message about them, from noon Polish time. **Implemented**: the daily job's noon run,
  after matching, sends each member
  one message per list naming each item's cheapest new offer, with a **🏷 Show deals**
  button. Only offers saved since the members were last told count, so nothing is
  announced twice, and offers already there when a store was chosen are not announced.
  Messages about one item can be turned off (FR-23a); all of them only by turning deal
  search off.
- **FR-23a** Any member can turn off new-deal messages about single items, and back on, for
  everyone on the list. **Implemented**: **🔕 Mute items** under a new-deals message, or
  **🔔 Deal messages** on the Deals screen, opens a screen with a 🔔/🔕 switch per open item.
  The other members are told, as of any list change. A muted item keeps its 🏷 price and its
  offers on the Deals screen; it is only left out of the messages. Turning its messages back
  on does not announce the deals that came while they were off.
- **FR-24** Without a Gemini API key on the server, deal search is off and the bot shows
  nothing about it. **Implemented.**

### 3.5 Thanking

- **FR-25** A member who gets a change message that reports a tick, on a shopping or a
  to-do list, can thank its author. **Implemented**:
  - **🙏 Thank you** first shows the thank-you, exactly as the author will get it. The
    phrase is in a random language from `domain/thank_you_phrases.py`. **🎲 Another
    language** picks a different one, and **✅ Send** sends it.
  - **✍️ Write** sends a message of one's own instead, of up to 1,000 characters.
  - A change message can thank once: sending takes its buttons away, and the bot refuses
    another thank-you from it (a double tap, a second one shown, a replayed button) for a
    week. That is remembered in memory, so not across a restart. A thank-you that could not
    be delivered can be tried again.
  - Only another member of the same list can be thanked, checked on every tap. Nothing is
    stored.
- **FR-26** Users can suggest new thank-you phrases, which the admin approves. **Implemented**:
  - `/settings` → **💛 Suggest a thank-you** asks for a phrase: one line of 1 to 60
    characters with at least one letter. A phrase that matches one in the file or one
    suggested before (even rejected) is refused; case, accents and emoji don't count. A
    user may have 3 suggestions waiting.
  - The admin gets each suggestion with **✅ Add** and **❌ Reject**. Their `/settings`
    shows **📋 Review suggestions (N)**, oldest first, in case a message was missed, and
    the admin dashboard (FR-27) lists them with the same buttons. A suggestion is decided
    once: a second decision (a double tap, or Telegram and the dashboard) is told it was
    already decided.
  - The suggester is told the outcome. Added phrases join the random pick for 🙏 Thank you.
  - The admin's own suggestions are added at once. Only the admin can decide, checked on
    every tap. Without `ALERT_CHAT_ID`, suggesting is off and `/settings` has nothing to
    set.

### 3.6 Administration

- **FR-27** The admin can see how the bot is doing on their phone and laptop, without the
  server. **Implemented**: a Telegram Mini App, opened with **📊 Dashboard**
  in the admin's `/settings` or the menu button next to their message field, in Telegram on
  the phone, Telegram Desktop or web.telegram.org.
  - **Usage:** users (joined this week, active today and this week), lists (shopping,
    to-do, shared, changed this week), open and completed items.
  - **Deal search:** each store's leaflets and offers that have not ended and the lists
    watching it, items muted by members, and the deals job's last 10 runs: leaflets and
    offers imported, lists matched and told, what waits for a later run, the daily quota
    reached, and the start of their failures. A warning when no run has finished for over
    26 hours.
  - **Gemini:** requests today per API key, by number (#1, #2, never the key), from the
    deals job and from the bot (matching when members open Deals), and when a key ran out of
    its daily quota. "Today" is Google's quota day, from midnight Pacific time. The bot's
    count starts again when it restarts.
  - **Health:** whether Telegram answers, running since, the version deployed and when,
    the bot's peak memory, the database's size, and the last 20 warnings and errors.
  - **Thank-you phrases:** how many suggestions wait, and the 20 oldest with how long
    they have waited, each with **✅ Add** and **❌ Reject** (FR-26). The suggester is told,
    as when the admin decides in Telegram. Who suggested a phrase is not shown.
  - Counts only, besides those suggestions: never a list's name, an item or a person's
    name.
  - Only the admin: Telegram signs who opened it, checked on every request. Needs
    `DASHBOARD_URL` and `DASHBOARD_PORT` on the server (`docs/DEPLOYMENT.md` §3).

## 4. Use cases

| ID    | Use case | Actor | Outline |
|-------|----------|-------|---------|
| UC-1  | Register | Anyone | Sends `/start`. The bot creates the user if they are new and shows the main commands. **Implemented.** Any private-chat message or button tap registers the sender, not only `/start`. |
| UC-2  | Create list | User | `/newlist`, chooses the type and sends a name. The bot creates the list, makes the user its owner and opens it. **Implemented.** |
| UC-3  | Add items | Member | Opens a list and sends one or more titles, one per line. The bot adds the items and shows the list. **Implemented.** |
| UC-4  | Tick or untick an item | Member | Taps an item button. The bot updates completion and edits the message. **Implemented.** |
| UC-5  | Remove an item | Member | Taps **✏️ Edit**, then the item. The bot deletes it and refreshes the list. **Implemented.** |
| UC-6  | View completed items | Member | Taps **👁 Show done**; completed items appear and can be unticked or cleared. **Implemented.** |
| UC-7  | Share a list | Owner | **👥 Members** → **🔗 Invite someone**. The bot replies with a deep link to forward to the other person. **Implemented.** |
| UC-8  | Accept an invitation | Invitee | Opens the link, presses Start, sees the list name and taps **✅ Join**. The bot adds them as an editor and tells the other members. **Implemented.** |
| UC-9  | See others' changes | Member | Another member ticks an item, and this member's view updates or they get a notice. |
| UC-10 | Delete a list | Owner | **✏️ Edit** → **🗑 Delete list**, then confirms. The bot deletes the list for everyone. **Implemented.** |
| UC-11 | Manage members | Owner | **👥 Members**, then **❌ Remove** and confirm. The removed member is told. Editors see **🚪 Leave list** instead. **Implemented.** |
| UC-12 | Find deals | Member | On a shopping list, **🏷 Find deals**, then ticks stores. Items on offer get a 🏷 with the price; **🏷 Deals** lists the offers. **Implemented.** |
| UC-13 | Hear of new deals | Member | The day's new leaflets have offers for open items: at noon every member gets "🏷 New deals for 🛒 Groceries" and can tap **🏷 Show deals**, or **🔕 Mute items** to stop hearing about some of them. **Implemented.** |
| UC-14 | See how the bot is doing | Admin | **📊 Dashboard** in `/settings` or the menu button opens the usage totals, the thank-you phrases waiting (to add or reject), deal search, Gemini use and the bot's health. **Implemented.** |

### Telegram constraint that shapes UC-7, UC-8 and UC-9

A bot cannot start a private conversation. It can only message users who have pressed
**Start** in a chat with it, and it loses the ability if they block it. Therefore:

- Both people must start the bot before they can collaborate. The deep link handles this
  for the invitee, because opening it shows a **Start** button.
- Invitations are delivered by the owner forwarding a link, not by the bot messaging the
  invitee by username.
- Notifications to members who blocked the bot fail, and must be handled without errors
  reaching the user who made the change.

## 5. Non-functional requirements

- **Scale:** a few users, at most hundreds of items per list. SQLite and long polling are
  sufficient.
- **Responsiveness:** callback queries are answered promptly, well within Telegram's
  timeout, so the button spinner does not hang.
- **Consistency:** concurrent ticks by two members must not leave an item in a state neither
  of them chose (see TELEGRAM_INTEGRATION.md §4), and members acting at the same moment
  cannot push a list past its caps (DATABASE.md §5).
- **Privacy:** the bot stores only the data it needs: Telegram ID, first name and
  username, plus list content. Deal search sends leaflet pages to Google Gemini, and the
  open item names of lists that watch stores, to match them with offers; the stores screen
  says so before anyone picks a store. No user names or IDs go with them. The search words
  Gemini names for an item are kept with it and deleted with it. On Gemini's free
  tier, Google may use what it receives to improve its products.
- **Security:** invitation tokens are unguessable, expiring and single-use. Every action
  checks membership; callback data is never trusted on its own.
- **Operability:** configuration comes from environment variables; logs go to stderr. On a
  server the bot runs as a systemd service with daily database backups, is deployed from
  GitHub once CI passes, and tells the admin on Telegram when it, a backup, a deploy or the
  daily leaflet import fails (DEPLOYMENT.md).
- **Cost:** deal search fits Gemini's free tier. Its daily request quota is a limit, not a
  failure: what is left waits for the next morning. Keys of several Google projects add up
  their quotas: each is used until its own runs out.

## 6. Future functionality

Candidates, not commitments:

- `VIEWER` role (read-only members).
- Quantities, units and categories for shopping items; reordering items.
- List archiving.
- Reminders and due dates for to-do items.
- Recurring lists (for example a weekly shop).
- Inline mode for sharing a list into any chat.
- Group-chat lists.
- Webhooks instead of long polling for hosted deployment.
- PostgreSQL instead of SQLite.
- Localisation.

## 7. Open questions

1. Should members be able to mute the change notices of a list? Not needed while a trip
   makes one notification; revisit if people ask.

### Resolved

- *How item changes reach the other members* (2026-12-14): notifications (option B in
  TELEGRAM_INTEGRATION.md §7), coalesced into one message per member, list and author.
  Other members' open list messages are not edited in place.

- *Display name for users without a username* (2026-12-14): the Telegram first name is
  stored and refreshed on every update. It is shown when there is no username.
- *Can editors rename a list?* (2026-12-14): yes. Implemented with sharing.
- *Does removing an item delete it or archive it?* (2026-12-14): it deletes it permanently.
  Completed items already serve as the "done" history until they are cleared.
- *Invitation lifetime and use* (2026-12-14): 24 hours, single use, as proposed. Opening a
  link asks before joining, so a link preview cannot use it up; declining leaves it usable.
  Only the SHA-256 of the token is stored.
- *Who is told about membership changes* (2026-12-14): the other members when someone joins
  or leaves, the removed member when removed, and all other members when a list is deleted.
  Notices are best effort: a member who blocked the bot is skipped.
- *Mistaken taps* (2026-12-15): a change reaches the other members 2 seconds after it is
  made. Ticking an item and unticking it again within them (or the reverse) tells no one.
  (2026-12-17) Unticking it later takes the tick out of the message again, rather than
  adding "unticked": the user found both lines confusing. A message left empty is deleted.
- *When members hear of new deals* (2026-12-17): from 12:00 Polish time, not straight after
  the morning import (about 09:40). The import stays at 09:30, when Gemini's daily quota
  starts again; the job runs again at noon to send the messages.
- *Muting deal messages* (2026-12-17): per item, one switch for the whole list that any
  member may flip, from the new-deals message and from the Deals screen. Muting only stops
  the messages: the item keeps its 🏷 price and its offers on the Deals screen.
- *Admin dashboard* (2026-12-17): a Telegram Mini App, opened inside Telegram only (no
  sign-in page for a plain browser), with counts only, never what people wrote. Served by
  the bot itself on a free address, to stay free and light on a 1 GB VM. Suggested
  thank-you phrases are the one exception: the admin decides on them there too, and sees
  them in Telegram anyway.
