# Staff asset numbers

For new assets, leave Asset Number set to **Automatic** to generate the next available
number from `MTS0001` through `MTS9999`, inclusive. Already occupied codes (including
archived or deleted assets) are skipped. The automatic sequence is global, does not
rewrite existing asset numbers, and stops with a conflict rather than wrapping at the
limit.

**Manual** remains available for existing business identifiers and legacy workflows.
Manual numbers still have to be unique. A manually assigned MTS code is reserved and
will be skipped when the automatic sequence reaches it. Customer serial numbers and
asset tags are separate fields and are not changed by this numbering rule.
