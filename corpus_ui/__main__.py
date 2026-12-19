import os

from corpus_ui.app import app

app.run(port=int(os.environ.get("PORT", "5055")), debug=False)
