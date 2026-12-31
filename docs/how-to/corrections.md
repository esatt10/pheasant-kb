# Correct an answer

When an answer is wrong, say so in the chat: *@agent That's wrong, it is 500*. Or press **Correct this**
below the answer. You get a card with the question, what was wrong and what is right. Change what
you need and press **Save correction**.

From then on:

- Search and answers put your correction before the source passages it is about, and say that a
  person gave it.
- The document it is about shows the correction.
- An answer kept for reuse from before the correction is not used again.
- The source file itself is not edited.

## Companies in a GTM catalog

If the answer used a company page, or you name a company (*Change the city of Acme to
Indianapolis*), the card also lists that company's fields. Pick one and the field itself changes:
the company page is written again with your value, and research does not overwrite it. A value that
does not fit the field, such as words for a number, is refused and nothing changes.

Undo gives the field back to what it was, including a value someone had set by hand before.

## The ledger

**Knowledge gaps**, *Corrections* lists every correction, who gave it and when. Entries are only
ever added: undoing or replacing one adds a line and keeps the earlier one. The database refuses to
change or delete them.

A question about an earlier date uses the corrections of that date. Before you corrected it, the
answer is the old one; after, the new one; after an undo, the old one again. *As it was on* shows
the ledger on any day.

## Who can

Saving needs `artifacts.manage`. You can undo your own; someone who manages sources can undo any. An agent can only
propose a correction (`correct_answer`), and it does nothing until a person accepts it.

## Mark an answer unanswered

**Mark unanswered** below an answer puts its question in Knowledge gaps. Web pages found for that
answer are then left out of the knowledge base and are not synced, unless another answer used them.

**Undo**, next to it or later under **Knowledge gaps**, *Marked unanswered*, takes the mark back. The
gap closes if nobody else reported it, and the web pages come back with the next sync.

## Limits

- A correction is matched by its question or by the document it is about. A question in very
  different words about other documents may miss it.
- It does not start a new check of watched questions or verified answers.
