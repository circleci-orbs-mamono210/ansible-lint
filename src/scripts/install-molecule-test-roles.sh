#!/bin/bash

for requirements in molecule/*/requirements.yml; do
    [[ -f "$requirements" ]] || continue
    ansible-galaxy install -r "$requirements"
done
