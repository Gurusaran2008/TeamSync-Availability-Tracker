web: flask --app app db upgrade && gunicorn --workers 2 --threads 4 --timeout 120 --access-logfile - app:app
