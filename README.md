DBATU Result App V8

1. Open Command Prompt in this folder.
2. Install dependencies:
   pip install -r requirements.txt
3. Start the app:
   python app.py
4. Open http://127.0.0.1:5000/

V8 keeps multiple analysed result PDFs in a local SQLite database.
Upload PDF -> Analyse -> select an active result record -> Search PRN/Seat.
Previously analysed records remain available after restarting the app.

The working dynamic DBATU parser from V7 is retained as dbatu_result_parser.py.
