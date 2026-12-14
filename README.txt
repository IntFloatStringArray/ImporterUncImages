IMPORTERUNC BULK IMAGE DOWNLOADER — Windows

1. Extract the ZIP to a permanent folder, e.g. C:\ImporterUnc\ImageDownloader.
2. Install Python 3 if needed (the Windows py launcher must be available).
3. Drag your catalogue XLSX onto Run_Downloader.bat. The first run creates
   a virtual environment and installs requests and Pillow.
4. Review images\PRODUCT-ID\PRODUCT-ID-1.webp and image_download_report.csv.
   The original workbook is never changed. Correct failed source URLs in
   Excel and rerun; previously successful unchanged URLs are skipped.

The script checks that the response decodes as a real image, converts it to
WebP, retains aspect ratio, and resizes only if larger than 1200 x 1200.
It reports low-resolution images (height below 600 pixels), missing URLs,
HTTP errors, HTML responses and unsupported images. It does not bypass
access controls, find replacement URLs, identify watermarks, check rights,
or confirm the image matches the region/edition. Review these manually.
Only download and republish images you are authorised to use.

Command line (PowerShell, from the extracted folder):
  py -3 -m venv .venv
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt
  .\.venv\Scripts\python.exe download_images.py "C:\path\catalogue.xlsx"

To populate candidate GitHub URLs, point --output to your local cloned image
repository root and --base-url to its corresponding raw GitHub URL prefix:
  .\.venv\Scripts\python.exe download_images.py "C:\path\catalogue.xlsx" --output "C:\path\ImporterUncImages" --base-url "https://raw.githubusercontent.com/IntFloatStringArray/ImporterUncImages/main"
Review the files before committing/pushing them using GitHub Desktop or git.
Candidate URLs are NOT confirmed public until the files are uploaded.

For Supabase, upload the reviewed image folders to an authorised public
storage bucket and use its public URL prefix as --base-url. Never include
service-role keys in public client code. This script does not upload.

To automate a repeated local run, use Windows Task Scheduler: set Program to
C:\ImporterUnc\ImageDownloader\.venv\Scripts\python.exe, Arguments to
 download_images.py "C:\path\catalogue.xlsx" --output images --report image_download_report.csv
and Start in to C:\ImporterUnc\ImageDownloader. Use a fixed catalogue path.
A daily schedule is sufficient; new/changed URLs will be processed.
For a clean first run with a separate catalogue, use a separate report path.
