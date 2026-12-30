"""Production server settings."""

# Threads let other pages and audio load while a request waits for Gemini.
workers = 2
threads = 8
# Longer than the two 45-second Gemini calls combined.
timeout = 120
# Load the app once, so workers do not race to create the database and secret.
preload_app = True
