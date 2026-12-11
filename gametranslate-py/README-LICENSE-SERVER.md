# GameTranslate licensing server

## Local development

Requires Node.js 18 or newer.

PowerShell:

    cd gametranslate-py
    npm install
    $env:ADMIN_SECRET = "replace-this-with-a-long-random-secret"
    node server.js

The app connects to http://127.0.0.1:3000.

## Free account

Open http://127.0.0.1:3000, sign in with Google, and claim the Free key.
Each verified Google account gets one lifetime Free allocation of 1,000 words.
Claiming again returns the same key and remaining balance; it does not refill it.

The first desktop installation that activates a key binds it to that device.
The same installation can activate it again; another device cannot use the key.

## Paid keys

Create a key only after payment has been confirmed. With the server running and
ADMIN_SECRET set in that server process, use PowerShell:

    $headers = @{ Authorization = "Bearer replace-this-with-a-long-random-secret" }
    $body = @{ plan = "plus"; days = 30 } | ConvertTo-Json
    Invoke-RestMethod -Uri "http://127.0.0.1:3000/api/admin/create-code" -Method Post -Headers $headers -ContentType "application/json" -Body $body

Use plan = "pro" for the 100-million-word Pro plan.
The server returns a code. Give that code to the customer.

Extend an existing paid code:

    $body = @{ code = "GT-XXXX-XXXX"; days = 30 } | ConvertTo-Json
    Invoke-RestMethod -Uri "http://127.0.0.1:3000/api/admin/extend-code" -Method Post -Headers $headers -ContentType "application/json" -Body $body

Plus and Pro word balances reset at the start of each UTC calendar month.
The paid subscription countdown starts when the key is first activated in the desktop app.
Free does not reset.

## Important deployment note

This localhost server is for local testing only. Every customer's 127.0.0.1
points to that customer's own computer. A real paid product needs one centrally
hosted HTTPS licensing server and shared production storage/database. Do not publish
ADMIN_SECRET in the application or website.


## Pro translation notes

Pro uses an on-device M2M100 418M int8 model for non-English source languages. The first non-English Pro use downloads about 491 MB of model weights. The multilingual translation model covers 101 languages, but actual game-screen OCR support is narrower; the app only accepts languages for which its selected RapidOCR recognition profile is available. Some low-resource languages may still produce weaker OCR/translation quality. English continues to use the smaller OPUS-MT model.
