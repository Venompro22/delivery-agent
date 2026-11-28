#!/bin/bash
# 🎡 Data flywheel: pull feedback from the server → retrain → deploy the smarter brain
set -e
SERVER="scr-ysf2006@172.20.10.6"

echo "📥 1/3 Pulling feedback from the server..."
# Feedback lives in the server's feedback table now; export it as JSONL (intent_nn.py imports it).
ssh "$SERVER" 'cd ~/delivery-agent && .venv/bin/python -c "import json, feedback; [print(json.dumps(r, ensure_ascii=False)) for r in feedback.FeedbackStore(\"orders.db\").all()]"' > feedback.jsonl.tmp \
  && mv feedback.jsonl.tmp feedback.jsonl || { rm -f feedback.jsonl.tmp; echo "    (no feedback yet)"; }

echo "🏋️ 2/3 Retraining intent_nn..."
python3 intent_nn.py | grep -E "📚|🧪 Accuracy|🎓"

echo "🚀 3/3 Deploying the new brain..."
./deploy.sh