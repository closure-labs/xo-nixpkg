# Rolling delivery and versioned releases

Successful protected-main qualification can propose `purpose=rolling` for native
review. Merging the approved release request starts `publish.yml` on protected
main. Rolling delivery publishes the complete approved product, including
latest, stable, rolling, libvhdi, and the approved supply-protector and
automation-runtime roots. Only missing cache objects are uploaded. The
publisher requires exact NAR identity and hands off the authenticated product
packet to the public products registry.

## Versioned publication

Dispatch **Propose qualified release** with `purpose=release` and the exact
qualification run. Provide the attempt to select a specific run attempt. Review
and merge the resulting request. The publisher rechecks live admission and
verifies cache and handoff. A new project `VERSION` gets its own immutable tag
and GitHub Release. A newly qualified XO cut can advance the series and channel
refs when the current project version already has a release.

Only this versioned path advances the floating `latest` and `stable` Git tags
and the `xo-MAJOR.MINOR` branches matching the approved upstream series for
both channels. The publisher updates the active branches and both tags
atomically to the exact qualified downstream commit. If the security fallback
makes `stable` use `latest`, publication advances a single series branch.
Inactive series branches retain their last published snapshots.

When `latest` tracks 6.12 and `stable` tracks 6.11, use `/xo-6.12#latest` and
`/xo-6.11#stable`. Both series branches contain the same flake with `latest` as
its default output. Use `/latest#latest` and `/stable#stable` when following the
floating Git tags.

Project `v0.*` and XO package `v6.*` tags have independent immutable identities.
Maestro tracks project release tags and verifies the exact published handoff.

Scheduling recognizes an active or successful rolling or release publication
for the exact run and attempt to avoid duplicate cache and handoff work. Fresh
observations are required before historical success suppresses bulk work. Only
the known workflow, purpose and exact approved attempt can authorize
publication. Retrying versioned delivery requires current admission.
