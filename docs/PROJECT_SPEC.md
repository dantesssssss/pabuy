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

Roles are per list: the same person can own one list and edit another.

### Permission matrix

| Action                                      | OWNER | EDITOR |
|---------------------------------------------|:-----:|:------:|
| View the list and its items                 | ✅    | ✅     |
| Add, remove, complete and uncomplete items  | ✅    | ✅     |
| Rename the list                             | ✅    | ✅     |
| Create an invitation link                   | ✅    | ❌     |
| Remove a member                             | ✅    | ❌     |
| Leave the list                              | ❌ (must delete instead) | ✅ |
| Delete the list                             | ✅    | ❌     |

Creating invitations and removing members count as managing membership, so they are
owner-only, as the requirements state. Until sharing lands every member is an owner; the
owner-only check on deleting a list is already enforced (`ListMember.ensure_can_delete_list`).

## 3. Functional requirements

### 3.1 Personal lists

FR-1 to FR-8 are **implemented**.

- **FR-1** A user can create a list of type `TODO` or `SHOPPING`, with a name (1 to 100
  characters after collapsing whitespace). A user can be a member of at most 30 lists; the
  invitation flow must check this too when sharing lands.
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

- **FR-9** The owner can create an invitation for a list, delivered as a Telegram deep link.
- **FR-10** Opening the link and pressing **Start** shows the invitee the list name and lets
  them accept. Accepting makes them an `EDITOR`.
- **FR-11** An invitation expires after a fixed time and can be used once.
- **FR-12** All members see the same items and completion state.
- **FR-13** A completed item shows who completed it.
- **FR-14** Changes made by one member become visible to the others: their displayed list is
  refreshed or they are notified. The mechanism is open (see TELEGRAM_INTEGRATION.md §7).
- **FR-15** The owner can remove a member; an editor can leave.

### 3.3 Telegram interface

- **FR-16** The bot works in private chats only.
- **FR-17** Lists are shown as messages with inline keyboards, one button per item, that
  toggle completion through callback queries. **Implemented.**
- **FR-18** After an action the bot edits the existing list message instead of sending a
  new one wherever possible. **Implemented.** The exception is adding items: the list is
  sent again as a new message, so it appears below the items the user just typed.
- **FR-19** Invitations use `t.me/<bot>?start=<token>` deep links.

## 4. Use cases

| ID    | Use case | Actor | Outline |
|-------|----------|-------|---------|
| UC-1  | Register | Anyone | Sends `/start`. The bot creates the user if they are new and shows the main commands. **Implemented.** Any private-chat message or button tap registers the sender, not only `/start`. |
| UC-2  | Create list | User | `/newlist`, chooses the type and sends a name. The bot creates the list, makes the user its owner and opens it. **Implemented.** |
| UC-3  | Add items | Member | Opens a list and sends one or more titles, one per line. The bot adds the items and shows the list. **Implemented.** |
| UC-4  | Tick or untick an item | Member | Taps an item button. The bot updates completion and edits the message. **Implemented.** |
| UC-5  | Remove an item | Member | Taps **✏️ Edit**, then the item. The bot deletes it and refreshes the list. **Implemented.** |
| UC-6  | View completed items | Member | Taps **👁 Show done**; completed items appear and can be unticked or cleared. **Implemented.** |
| UC-7  | Share a list | Owner | Asks for an invite. The bot replies with a deep link to forward to the other person. |
| UC-8  | Accept an invitation | Invitee | Opens the link, presses Start, sees the list name and accepts. The bot adds them as an editor. |
| UC-9  | See others' changes | Member | Another member ticks an item, and this member's view updates or they get a notice. |
| UC-10 | Delete a list | Owner | **✏️ Edit** → **🗑 Delete list**, then confirms. The bot deletes the list for everyone. **Implemented.** |
| UC-11 | Manage members | Owner | Sees the members and removes one. |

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
  of them chose (see TELEGRAM_INTEGRATION.md §4).
- **Privacy:** the bot stores only the data it needs: Telegram ID, first name and
  username, plus list content.
- **Security:** invitation tokens are unguessable, expiring and single-use. Every action
  checks membership; callback data is never trusted on its own.
- **Operability:** configuration comes from environment variables; logs go to stderr.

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

1. Invitation lifetime (proposed: 24 hours) and whether one invitation may admit more than
   one person (proposed: single use).
2. How changes propagate to other members: edit their open list message, send a
   notification, or both. Should notifications be optional per user?

### Resolved

- *Display name for users without a username* (2026-12-14): the Telegram first name is
  stored and refreshed on every update. It is shown when there is no username.
- *Can editors rename a list?* (2026-12-14): yes. Renaming will be built with sharing, when
  editors first exist.
- *Does removing an item delete it or archive it?* (2026-12-14): it deletes it permanently.
  Completed items already serve as the "done" history until they are cleared.
