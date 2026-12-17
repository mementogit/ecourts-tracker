# Legal note

**This is not legal advice.** No Indian law says, in so many words, that a tool
like this is legal. The points below are the laws and principles that support
using it the way it is designed to be used: by one person, for their own cases,
through the normal public eCourts and e-Jagriti websites.

## How the tool behaves

- It only opens the public eCourts website (`services.ecourts.gov.in`) and the
  public e-Jagriti case search (`e-jagriti.gov.in`), the same pages anyone can
  open in a browser.
- **You type the captcha yourself.** The script does not solve, skip or bypass
  captchas, and it does not use private or undocumented APIs.
- It does not log in, hide that it is a browser, or get past any access control.
- It pauses between requests and handles one case at a time, so it puts no more
  load on the court servers than a person clicking through the pages.
- It saves copies for the user's own reference. It does not republish them.

## Laws and principles that support this use

### Copyright Act, 1957, Section 52(1)(q)(iv)

Reproducing or publishing **any judgment or order of a court, tribunal or other
judicial authority** is not copyright infringement, unless that body has
prohibited it. Consumer commissions' daily orders and judgments on e-Jagriti fall
under this too. Saving copies of orders
and daily status pages from your own cases falls within this.
([Section 52 text](https://indiankanoon.org/doc/648494/))

### Open justice

Indian courts follow the principle that court proceedings are open to the
public. The Supreme Court has upheld this, for example in *Swapnil Tripathi v.
Supreme Court of India* (2018), which allowed live-streaming of court
proceedings. eCourts publishes case status, cause lists and orders for this
reason.

### Digital Personal Data Protection Act, 2023, Section 3(c)

The Act does not apply to:

- (i) personal data processed by an individual for a **personal or domestic
  purpose**, or
- (ii) personal data that is made publicly available by a person who is under a
  legal obligation to make it public.

Case details on eCourts are published by the courts, and this tool is meant for
an individual's own use.

### Information Technology Act, 2000, Sections 43 and 66

These sections cover getting into a computer system **without the owner's
permission**, for example by hacking, bypassing security, or causing damage. This
tool only opens pages that the public is invited to use, with a human solving
the captcha, and at a normal pace. Do **not** change the script to solve captchas
automatically, remove the pauses, or fetch cases in bulk. That could fall foul of
these sections and the site's terms.

## Your responsibilities if you use this code

- Use it only for cases you are a party to, or are handling professionally.
- Respect the eCourts website's terms and policies and any court order that
  restricts publication (for example, in-camera, family or juvenile matters).
- Do not publish other people's personal data taken from case records.

The software is provided "as is" under the MIT License (see `LICENSE`), with no
warranty. The author is not responsible for how others use it.
