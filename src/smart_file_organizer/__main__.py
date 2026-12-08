"""Allow ``python -m smart_file_organizer``."""

# Load the app startup instructions.
from smart_file_organizer.main import main

# Run them and give their success or failure result to the system.
raise SystemExit(main())
