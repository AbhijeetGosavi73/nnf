# NSE Contract Check

Upload the previous and current NSE F&O contract snapshots as `.txt` files. Set the session date in IST, then select **Compare snapshots**. The server runs the contract checker and returns an import-check summary and a futures changes CSV. The upload limit is 50 MB per file. The app processes uploads in memory.

## Run locally

Use Python 3.13 and run these commands from the project directory.

```sh
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

## Deploy to Streamlit Community Cloud

1. Push the project to GitHub. Include `app.py`, `check_nse_contracts.py`, `requirements.txt`, `.streamlit/config.toml`, `.gitignore`, and `README.md`. The `.gitignore` excludes the local snapshots and generated report folders.
2. Open [Streamlit Community Cloud](https://share.streamlit.io/) and choose **Create app**.
3. Select your GitHub repository and branch. Set the main file path to `app.py` and select Python 3.13 in **Advanced settings**.
4. Select **Deploy**. Open the app URL and upload the snapshots there.

Direct uploads to Vercel Functions exceed the platform's request limits with the 26–32 MB snapshots in this workspace. Vercel's default cap is 4.5 MB, and its higher opt-in cap is 20 MiB. [Vercel Function limits](https://vercel.com/docs/functions/limitations#request-body-size)
