// Client for the ccbelt service's local HTTP API. The URL and per-launch token come from
// panel.url, which the service writes (mode 0600) every time it starts.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Soup from 'gi://Soup?version=3.0';

Gio._promisify(Soup.Session.prototype, 'send_and_read_async');

const TOKEN_HEADER = 'X-Ccbelt-Token';

export class ApiError extends Error {
    constructor(message, code) {
        super(message);
        this.code = code;
    }
}

export class Api {
    constructor() {
        this._session = new Soup.Session({timeout: 10});
        this._base = null;
        this._token = null;
    }

    get(path) {
        return this._request('GET', path);
    }

    post(path, body) {
        return this._request('POST', path, body);
    }

    destroy() {
        this._session.abort();
        this._session = null;
    }

    async _request(method, path, body) {
        // A restarted service has a new port and token: on a failure with cached ones, reload once.
        const hadCache = this._base !== null;
        try {
            return await this._send(method, path, body);
        } catch (e) {
            if (!hadCache || !(e instanceof ApiError) || !['unreachable', 'forbidden'].includes(e.code))
                throw e;
            this._base = null;
            return await this._send(method, path, body);
        }
    }

    async _send(method, path, body) {
        if (this._base === null)
            this._load();
        const message = Soup.Message.new(method, `${this._base}${path}`);
        if (!message)
            throw new ApiError('Bad request URL.', 'bad_url');
        message.get_request_headers().append(TOKEN_HEADER, this._token);
        if (body !== undefined) {
            const bytes = new GLib.Bytes(new TextEncoder().encode(JSON.stringify(body)));
            message.set_request_body_from_bytes('application/json', bytes);
        }
        let response;
        try {
            response = await this._session.send_and_read_async(message, GLib.PRIORITY_DEFAULT, null);
        } catch (_e) {
            throw new ApiError("ccbelt isn't responding. Run `ccbelt doctor` in a terminal.", 'unreachable');
        }
        const status = message.get_status();
        const raw = response.get_data();
        let data = {};
        try {
            data = JSON.parse(new TextDecoder().decode(raw ?? new Uint8Array()));
        } catch (_e) {
            data = {};
        }
        if (status === 403)
            throw new ApiError('ccbelt rejected the request.', 'forbidden');
        if (status >= 400 || data.ok === false)
            throw new ApiError(data.message || `ccbelt returned an error (${status}).`, data.error || 'http');
        return data;
    }

    _load() {
        const path = GLib.build_filenamev([GLib.get_user_state_dir(), 'ccbelt', 'panel.url']);
        let text;
        try {
            const [, contents] = GLib.file_get_contents(path);
            text = new TextDecoder().decode(contents).trim();
        } catch (_e) {
            throw new ApiError("ccbelt isn't running. Run `ccbelt install` (or `ccbelt doctor`) in a terminal.",
                'not_running');
        }
        const match = text.match(/^(http:\/\/127\.0\.0\.1:\d+)\/\?t=([\w-]+)$/);
        if (!match)
            throw new ApiError('ccbelt wrote an unexpected panel.url.', 'not_running');
        [, this._base, this._token] = match;
    }
}
