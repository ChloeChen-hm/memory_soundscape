"""Private photographs, local for development and Supabase for Vercel."""

from pathlib import Path

from flask import Response, abort, send_from_directory


def bucket(app):
    from supabase import create_client

    return create_client(
        app.config["SUPABASE_URL"], app.config["SUPABASE_SERVICE_ROLE_KEY"]
    ).storage.from_(app.config["SUPABASE_STORAGE_BUCKET"])


def save_photo(app, filename, upload):
    if app.config["SUPABASE_URL"]:
        bucket(app).upload(
            filename,
            upload.read(),
            file_options={"content-type": "image/jpeg", "upsert": "false"},
        )
    else:
        directory = Path(app.config["UPLOAD_FOLDER"])
        directory.mkdir(parents=True, exist_ok=True)
        upload.save(directory / filename)


def delete_photo(app, filename):
    if Path(filename).name != filename:
        raise ValueError("Invalid photo key")
    if app.config["SUPABASE_URL"]:
        bucket(app).remove([filename])
    else:
        (Path(app.config["UPLOAD_FOLDER"]) / filename).unlink(missing_ok=True)


def serve_photo(app, filename):
    if Path(filename).name != filename:
        abort(404)
    if app.config["SUPABASE_URL"]:
        # Caller checks ownership first. Never expose service credentials or a public bucket URL.
        from storage3.exceptions import StorageApiError

        try:
            data = bucket(app).download(filename)
        except StorageApiError as error:
            if str(getattr(error, "status", getattr(error, "statusCode", ""))) == "404":
                abort(404)
            abort(503, description="Photo storage is temporarily unavailable.")
        return Response(data, mimetype="image/jpeg")
    return send_from_directory(Path(app.config["UPLOAD_FOLDER"]).resolve(), filename)
