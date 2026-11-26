#!/bin/bash
K=${FLAGSMITH_CLIENT_ENV_KEY:?set it in your shell, never committed}
for i in $(seq 1 ${2:-10}); do curl -s -H "X-Environment-Key: $K" "https://edge.api.flagsmith.com/api/v1/identities/?identifier=$1_$i" | /c/Users/KIIT/Desktop/AI_Proj/flagsmith_pahse2_dummy/.venv/Scripts/python.exe -c "
import sys,json;d=json.load(sys.stdin);print([f['feature_state_value'] for f in d['flags'] if f['feature']['name']=='guardian_demo_spike'][0])"; done | sort | uniq -c
