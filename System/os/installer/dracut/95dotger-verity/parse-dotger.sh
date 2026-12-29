#!/bin/sh
# Sourced by dracut. The immutable UKI commandline supplies all root parameters.
if [ "$(getarg root=)" = dotger ]; then
    root=block:/dev/mapper/dotger-root
    rootok=1
    export root rootok
    wait_for_dev /dev/mapper/dotger-root
fi
