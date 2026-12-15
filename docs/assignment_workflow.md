# Assignments and the work list

How work on synsets is assigned, how it moves through a linguist’s work list, and who can edit a synset in the meantime.

The first sections are for everyone.
After them, [For the project lead](#for-the-project-lead) is about assigning and managing work in the admin, and [For linguists](#for-linguists) about doing it in the editor.

## In short

1. The project lead filters the synsets in the admin and assigns a batch of them to a linguist.
2. The synsets appear on the linguist’s work list, and nobody else can edit them (besides admin users).
3. The linguist works on each synset, sets its status to match the goal of the assignment, and clicks **Mark as done**.
4. The work on a synset is only finished once it has been reviewed.

## Terms

| Term | Meaning |
|---|---|
| Assignment | A piece of work for one person on one synset. It has a goal, and can have instructions and a due date. |
| Goal | What to do with the synset: **To complete** or **To review**. |
| Open | Not marked as done yet. |
| Work list | A person’s own assignments. It is the first page they see after logging in. |
| Locked | A synset with an open assignment. Only the person whose turn it is can edit it (besides admin users). Everyone else can view it. |
| Admin user | Someone with access to the admin, such as the project lead. |

## Who can edit a synset

| The synset has | Who can edit it |
|---|---|
| No open assignment | Anyone who is logged in |
| One open assignment | The person it is assigned to |
| Both an open “to complete” and an open “to review” | The completer. Once they mark their work as done, the reviewer |

Everyone else can view the synset, and its page says who has it.

Admin users can always edit a locked synset.
This is for exceptions, as their edits can clash with the work of the person who has it.

## For the project lead

This part is for admin users, who assign work and keep track of it in the admin.

### Assigning work

Only admin users assign work.
Linguists can’t add work to their own work list.

There are two ways to assign work, below.
Both work for either goal: **To complete** or **To review**.

#### In bulk (preferred)

Work is best assigned from the list of synsets in the admin, even in small batches.
The filters there help to find synsets that need the same kind of work, and one set of instructions covers them all.

1. The project lead opens **Synsets** in the admin.
2. They filter the list by wordnet, and then by what needs work: status, part of speech, or a concern (a possible problem found by the quality checks).
   The **assigned** filter set to **Not assigned** leaves out synsets that have been assigned before.
3. They select the synsets.
   To go beyond the current page, they select all on the page, then click the link that selects all the results.
4. They run the action **Assign selected synsets to a user**.
5. They choose the person and the goal, and can add instructions (for example “Add the missing definition”) and a due date.
   These apply to every synset in the batch.
6. They click **Assign**.
   A message says how many synsets were assigned, and how many were skipped.

A synset is skipped, without affecting the rest of the batch, if:

- this person already has an assignment on it, open or done; or
- it already has an open assignment with the same goal, for anyone.

**The list should always be filtered by wordnet.**
Synsets in the source wordnet (Princeton WordNet) can’t be edited in the editor, so an assignment on one can’t be finished.

#### One at a time (not recommended, but possible)

For a one-off, **Add assignment** under **Assignments** in the admin adds a single assignment.
Only the target synset is filled in, and the source synset and target wordnet are left empty.
The target wordnet is filled in from the synset.

### When to assign reviews

A review is assigned in the same way as other work, with the goal **To review**.
What needs thought is when to assign it.

Nobody reviews their own work: a person can have only one assignment on a synset, ever.
There are two options:

- **Afterwards:** the review is assigned once the synset is complete and the first assignment is done.
  The synset is locked to the reviewer immediately.
  These synsets are found by filtering by the status complete.
  The **Not assigned** filter doesn’t help here: it shows only synsets that have never been assigned to anyone, so it would hide the ones that were just completed as an assignment.
- **Up front:** the bulk action is run twice on the same synsets, once for each person and goal.
  The review waits until the completer marks their work as done.

### Changing assignments

Assignments are changed under **Assignments** in the admin.
The filters there include the wordnet, the goal, the person, who assigned the work, whether it is done, and the due date.

- **Several at once:** the action **Edit selected assignments** changes the person, the instructions or the due date of the selected assignments.
  Fields left blank stay as they are.
  Filtering by **Not done** first makes sure that finished work isn’t changed too.
- **Giving the work to someone else:** the person is changed.
  The new person can’t already have an assignment on the same synset, for example as its reviewer.
- **Cancelling work:** the assignment is deleted.

An open assignment keeps its synset locked until it is marked as done, reassigned or deleted.
This doesn’t happen by itself, even when the due date has passed, so abandoned work needs one of these steps.

## For linguists

This part is for the people who do the work: what they see on their work list, and how they finish a piece of work.

### The work list

Each person sees only their own assignments, in two tabs:

- **To do:** open assignments.
  The soonest due come first, then those without a due date.
  Among equals, the one assigned first comes first.
- **Done:** finished assignments, the most recently done first.

Each row shows the synset, its status, and the due date (on the Done tab, the date it was done).
The arrow in front of the synset opens the rest: the instructions, the goal and the date it was assigned.
Both tabs can be filtered by wordnet and goal.

On the To do tab, each row also shows the next step:

| Situation | Shown in the **Next step** column |
|---|---|
| The synset doesn’t have the status that the goal needs | **Complete synset** or **Review synset**, which opens the synset |
| The synset has that status | **Mark as done** |
| It’s a review, and someone else hasn’t marked their work on the synset as done yet | “[Name] is still working on it.”, with no button |

### Working on a synset

**Complete synset** or **Review synset** on the work list opens the synset to work on.

The synset page shows the assignment at the top right: the goal, the due date and the instructions.
Until the synset has the status that the goal needs, it says which status that is.
Once it has, **Mark as done** appears there instead, and leads back to the work list.
A reviewer whose review is still waiting sees their assignment there too, with who still has the synset to complete.
Someone else who opens the synset sees, in the same place, who has it and whether they can still edit it.

Every edit is saved when it is made, and sets the synset’s status back to draft.
The status is therefore best set last, when all the edits are done.
When it is set to complete or reviewed, the editor may list possible problems, such as a word without a usage example.
The linguist can fix them, or set the status anyway if they don’t apply.

### Marking work as done

Setting the status says what state the synset is in.
**Mark as done** says that the person has finished with it.
They are separate steps, so changing the status, or editing the synset again, never moves anything into or out of a work list.

- **Mark as done** is on the work list and on the synset page.
  It appears only when the synset has exactly the status that the goal needs: complete for “to complete”, reviewed for “to review”.
  If a completer sets the status to reviewed, the button doesn’t appear until they set it to complete instead.
- It moves the assignment to the Done tab and ends that person’s turn.
  The synset is then locked to the reviewer, if one is waiting.
  Otherwise it is unlocked.
- It can’t be undone in the editor.
  If something was missed, the reviewer can fix it, or an admin user can.
- If the page was out of date (for example, the synset was edited in the meantime), nothing is marked as done, and a message says why.

## Example

The project lead wants a batch of isiZulu synsets without definitions fixed, and then reviewed.

1. **The work is assigned.**
   The project lead filters the synsets by wordnet and concern, selects them, and assigns them to Thandi to complete, with the instruction “Add the missing definition”.
   The same synsets are then assigned to Sipho to review.
2. **Thandi’s turn.**
   The synsets are on both work lists, but locked to Thandi.
   Sipho’s rows say “Thandi is still working on it.”
3. **Thandi completes a synset.**
   Thandi adds the definition, sets the status to complete, and clicks **Mark as done**.
   That synset moves to Thandi’s Done tab.
   It is now locked to Sipho, whose row shows **Review synset**.
   The other synsets are still Thandi’s.
4. **Sipho reviews it.**
   Sipho corrects a spelling mistake, which sets the synset back to draft.
   Nothing moves on either work list.
5. **Sipho finishes.**
   Sipho sets the status to reviewed and clicks **Mark as done**.
   The synset is unlocked.

If the project lead hadn’t assigned the review up front, the synset would have been unlocked after step 3, until someone was assigned to review it.

## Not available yet

- **Copying a synset into another wordnet as an assignment.**
  The admin accepts an assignment with only a source synset and a target wordnet, and the work list shows it with a **Create copy** button, but the button doesn’t do anything yet.
  Until it does, only existing synsets should be assigned.
- **Rights per wordnet.**
  Anyone who is logged in can edit any unlocked synset outside the source wordnet, and can be assigned work in any wordnet.
