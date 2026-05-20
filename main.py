import uvicorn
import re
import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
import yt_dlp
import logging
from urllib.parse import urlparse, quote
import time

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Universal Stream & Download API")

# yt-dlp options (no download, just extract info)
YDL_EXTRACT_OPTS = {
    'quiet': True,
    'no_warnings': True,
    'extract_flat': False,
    'skip_download': True,
    'no_color': True,
}

def is_valid_url(url: str) -> bool:
    """Basic URL validation."""
    try:
        result = urlparse(url)
        return all([result.scheme in ['http', 'https'], result.netloc])
    except:
        return False

def get_full_info(url: str) -> dict:
    """Extract all media information using yt-dlp."""
    with yt_dlp.YoutubeDL(YDL_EXTRACT_OPTS) as ydl:
        try:
            return ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as e:
            logger.error(f"Extraction error: {e}")
            raise HTTPException(status_code=400, detail=f"Cannot process URL: {e}")
        except Exception as e:
            logger.error(f"Internal error: {e}")
            raise HTTPException(status_code=500, detail=f"Server error: {e}")

# -------------------------------------------------------------------
# Endpoint 1: Get all available stream URLs (video/audio qualities)
# -------------------------------------------------------------------
@app.get("/streams", response_class=JSONResponse)
async def get_streams(url: str = Query(..., description="Media URL supported by yt-dlp")):
    """
    Returns a JSON array of all available formats with direct stream URLs.
    Each format includes: format_id, ext, resolution, filesize, vcodec, acodec, url.
    """
    if not is_valid_url(url):
        raise HTTPException(status_code=400, detail="Invalid URL provided.")

    info = get_full_info(url)
    formats = info.get('formats', [])

    if not formats:
        raise HTTPException(status_code=404, detail="No media formats found.")

    # Extract relevant fields and include the direct URL if present
    clean_formats = []
    for fmt in formats:
        f = {
            'format_id': fmt.get('format_id'),
            'ext': fmt.get('ext'),
            'resolution': fmt.get('resolution'),
            'width': fmt.get('width'),
            'height': fmt.get('height'),
            'filesize': fmt.get('filesize'),
            'vcodec': fmt.get('vcodec'),
            'acodec': fmt.get('acodec'),
            'tbr': fmt.get('tbr'),  # total bitrate
            'url': fmt.get('url'),  # direct stream URL (if available)
        }
        clean_formats.append(f)

    return JSONResponse(content={
        'title': info.get('title'),
        'duration': info.get('duration'),
        'uploader': info.get('uploader'),
        'formats': clean_formats,
        'disclaimer': 'Temporary stream URLs (expire ~6 hours). Educational use only.'
    })

# -------------------------------------------------------------------
# Endpoint 2: Download / stream the media file directly
# -------------------------------------------------------------------
@app.get("/download")
async def download_media(
    url: str = Query(..., description="Media URL to download"),
    format_id: str = Query('best', description="yt-dlp format selector (e.g., 'best', '22', 'bestvideo+bestaudio')")
):
    """
    Proxies the media file by extracting a direct stream URL and piping it to the client.
    This does NOT save the file to the server; it streams in real-time.
    """
    if not is_valid_url(url):
        raise HTTPException(status_code=400, detail="Invalid URL provided.")

    # Extract info and pick the requested format
    info = get_full_info(url)
    formats = info.get('formats', [])

    if not formats:
        raise HTTPException(status_code=404, detail="No formats available.")

    # Use yt-dlp's format selection logic
    ydl_opts = {'quiet': True, 'skip_download': True}
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        try:
            # This returns a format dictionary that matches the selector
            selected_format = ydl.build_format_selector(format_id)({
                'formats': formats,
                'format_id': format_id,
            })
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid format selection: {e}")

    if not selected_format:
        raise HTTPException(status_code=404, detail="Could not find a suitable format.")

    stream_url = selected_format.get('url')
    if not stream_url:
        raise HTTPException(status_code=500, detail="Direct stream URL not available for this format.")

    # Determine a safe filename
    title = info.get('title', 'media')
    ext = selected_format.get('ext', 'mp4')
    safe_title = re.sub(r'[\\/*?:"<>|]', "", title)[:100]  # remove invalid filename chars
    filename = f"{safe_title}.{ext}"

    # Stream the remote content asynchronously to the client
    async def content_stream():
        async with httpx.AsyncClient(timeout=300.0) as client:
            try:
                async with client.stream('GET', stream_url) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        yield chunk
            except Exception as e:
                logger.error(f"Streaming error: {e}")
                # Stream will be interrupted; client will see incomplete download
                return

    headers = {
        'Content-Disposition': f'attachment; filename="{quote(filename)}"',
    }
    if 'filesize' in selected_format and selected_format['filesize']:
        headers['Content-Length'] = str(selected_format['filesize'])
    if 'ext' in selected_format:
        headers['Content-Type'] = f'video/{selected_format["ext"]}' if selected_format['ext'] in ['mp4','webm'] else 'application/octet-stream'

    return StreamingResponse(content_stream(), headers=headers, media_type=headers.get('Content-Type', 'application/octet-stream'))

# Health check
@app.get("/health")
async def health():
    return {"status": "ok"}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
