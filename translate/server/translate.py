"""Translation of chat messages, on this machine. Nothing is sent anywhere.

The engine is CTranslate2 with the freely licensed Argos Translate models (one model per direction, for example
Spanish to English). A model is brought in once (`meshfu translate fetch es fr`, or `meshfu translate add FILE`)
and kept in <data folder>/translate/. The language of a message is guessed from the languages there are models for.

Short radio messages are hard: a two-word message is often guessed wrong, so a guess the detector is not sure of is
left alone, and the page always shows the original beside the translation.
"""
import json, os, re, threading, urllib.request, zipfile

INDEX = "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"
NAMES = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "pl": "Polish", "uk": "Ukrainian", "ru": "Russian",
         "ja": "Japanese", "zh": "Chinese", "ko": "Korean", "ar": "Arabic", "sv": "Swedish", "fi": "Finnish", "da": "Danish", "nb": "Norwegian", "cs": "Czech", "tr": "Turkish"}
# every language the Argos index has models for, both ways with English (the page offers these)
OFFERED = {"ar": "Arabic", "az": "Azerbaijani", "bg": "Bulgarian", "bn": "Bengali", "ca": "Catalan", "cs": "Czech", "da": "Danish", "de": "German", "el": "Greek",
           "eo": "Esperanto", "es": "Spanish", "et": "Estonian", "eu": "Basque", "fa": "Persian", "fi": "Finnish", "fr": "French", "ga": "Irish", "gl": "Galician",
           "he": "Hebrew", "hi": "Hindi", "hu": "Hungarian", "id": "Indonesian", "it": "Italian", "ja": "Japanese", "ko": "Korean", "ky": "Kyrgyz", "lt": "Lithuanian",
           "lv": "Latvian", "ms": "Malay", "nb": "Norwegian", "nl": "Dutch", "pb": "Portuguese (Brazil)", "pl": "Polish", "pt": "Portuguese", "ro": "Romanian",
           "ru": "Russian", "sk": "Slovak", "sl": "Slovenian", "sq": "Albanian", "sv": "Swedish", "sw": "Swahili", "th": "Thai", "tl": "Tagalog", "tr": "Turkish",
           "uk": "Ukrainian", "ur": "Urdu", "vi": "Vietnamese", "zh": "Chinese", "zt": "Chinese (traditional)"}
NAMES = {**OFFERED, **NAMES}
SENTENCE = re.compile(r"(?<=[.!?¿¡。])\s+")
MAX_TEXT = 1000


def _get(url, path, _step=""):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "MeshFu (translation models)"}), timeout=600) as r, open(path, "wb") as fh:
        while True:
            block = r.read(1 << 20)
            if not block:
                break
            fh.write(block)


class TranslateError(Exception):
    pass


class Translate:
    def __init__(self, folder):
        self.dir = folder                    # the plugin's own folder (ctx.data_dir), or any folder for the command line
        self._lock = threading.Lock()
        self._loaded, self._cache, self._detector = {}, {}, None

    # ---- what is installed
    def pairs(self):
        out = []
        for n in sorted(os.listdir(self.dir)) if os.path.isdir(self.dir) else []:
            m = re.fullmatch(r"([a-z]{2,3})_([a-z]{2,3})", n)
            if m and os.path.isdir(os.path.join(self.dir, n, "model")):
                out.append([m.group(1), m.group(2)])
        return out

    def status(self):
        try:
            import ctranslate2, sentencepiece  # noqa: F401
            engine = True
        except ImportError:
            engine = False
        pairs = self.pairs()
        return {"engine": engine, "pairs": [{"from": a, "to": b, "name": "%s to %s" % (NAMES.get(a, a), NAMES.get(b, b))} for a, b in pairs],
                "languages": sorted({x for p in pairs for x in p}), "names": NAMES}

    def add_file(self, path):
        """Bring in one .argosmodel file. Returns (from, to)."""
        if not zipfile.is_zipfile(path):
            raise TranslateError("That is not a translation model file.")
        with zipfile.ZipFile(path) as z:
            meta_name = next((n for n in z.namelist() if n.endswith("metadata.json") and n.count("/") == 1), None)
            if not meta_name:
                raise TranslateError("That file has no model description inside.")
            meta = json.loads(z.read(meta_name))
            a, b = str(meta.get("from_code", "")), str(meta.get("to_code", ""))
            if not re.fullmatch(r"[a-z]{2,3}", a) or not re.fullmatch(r"[a-z]{2,3}", b):
                raise TranslateError("That model does not say which languages it translates.")
            root = meta_name.split("/")[0] + "/"
            if root + "sentencepiece.model" not in z.namelist():
                raise TranslateError("That model uses a word-splitting method MeshFu does not support. Use a version of it that includes sentencepiece.model.")
            dest = os.path.join(self.dir, "%s_%s" % (a, b))
            if os.path.isdir(dest):
                import shutil
                shutil.rmtree(dest)
            os.makedirs(dest, exist_ok=True)
            for n in z.namelist():
                rel = n[len(root):]
                # only the parts the engine needs; nothing outside the model's folder
                if not n.startswith(root) or not rel or ".." in rel.split("/") or n.endswith("/") or not (rel.startswith("model/") or rel in ("sentencepiece.model", "metadata.json")):
                    continue
                out = os.path.join(dest, rel)
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with z.open(n) as src, open(out, "wb") as fh:
                    while True:
                        block = src.read(1 << 20)
                        if not block:
                            break
                        fh.write(block)
        self._loaded.pop((a, b), None)
        return a, b

    def fetch(self, langs, say=print, to="en", get=None):
        """Download the models between `to` and each language, both directions, from the Argos index. `get(url, path,
        step)` fetches one file to a path (the plugin passes MeshFu's own, which reaches only the hosts it was allowed);
        without it the files are fetched directly (the command line)."""
        get = get or _get
        os.makedirs(os.path.join(self.dir, "downloads"), exist_ok=True)
        index_path = os.path.join(self.dir, "downloads", "index.json")
        get(INDEX, index_path, "Getting the list of models")
        with open(index_path, encoding="utf-8") as fh:
            index = json.load(fh)
        os.remove(index_path)
        done = []
        for lang in langs:
            for a, b in ((lang, to), (to, lang)):
                entry = next((p for p in index if p.get("from_code") == a and p.get("to_code") == b), None)
                if not entry:
                    say("no model for %s to %s" % (a, b))
                    continue
                url = next((l for l in entry.get("links") or [] if str(l).startswith("https://")), "")
                if not url:
                    say("no download address for %s to %s" % (a, b))
                    continue
                step = "%s to %s" % (NAMES.get(a, entry.get("from_name") or a), NAMES.get(b, entry.get("to_name") or b))
                path = os.path.join(self.dir, "downloads", url.rsplit("/", 1)[1])
                say("fetching " + url)
                get(url, path, step)
                try:
                    done.append(self.add_file(path))
                except TranslateError:
                    os.remove(path)
                    older = url.rsplit("-", 1)[0] + "-1_0.argosmodel"       # the first release of every pair uses the supported method
                    say("that version is not supported; fetching " + older)
                    path = os.path.join(self.dir, "downloads", older.rsplit("/", 1)[1])
                    get(older, path, step)
                    done.append(self.add_file(path))
                os.remove(path)
        return done

    # ---- translating
    def _model(self, a, b):
        key = (a, b)
        if key not in self._loaded:
            import ctranslate2, sentencepiece
            folder = os.path.join(self.dir, "%s_%s" % (a, b))
            sp_file = os.path.join(folder, "sentencepiece.model")
            if not os.path.isfile(sp_file) or not os.path.isdir(os.path.join(folder, "model")):
                raise TranslateError("No model is installed for %s to %s." % (NAMES.get(a, a), NAMES.get(b, b)))
            if len(self._loaded) >= 4:                                   # models are large: keep only a few in memory
                self._loaded.pop(next(iter(self._loaded)))
            self._loaded[key] = (ctranslate2.Translator(os.path.join(folder, "model"), device="cpu", inter_threads=1, intra_threads=2), sentencepiece.SentencePieceProcessor(model_file=sp_file))
        return self._loaded[key]

    def detect(self, text, among):
        """(language, sure) for a text, choosing only among the languages given."""
        import py3langid
        if self._detector is None:
            self._detector = py3langid.langid.LanguageIdentifier.from_modelpath(os.path.join(os.path.dirname(py3langid.langid.__file__), py3langid.langid.MODEL_FILE), norm_probs=True)
        self._detector.set_languages([l for l in among if l in self._detector.nb_classes] or None)
        lang, prob = self._detector.classify(text)
        letters = sum(1 for c in text if c.isalpha())
        return lang, bool(prob >= 0.9 and letters >= 8)

    def translate(self, text, to="en", source=None):
        text = str(text or "").strip()[:MAX_TEXT]
        if not text:
            raise TranslateError("Nothing to translate.")
        key = (text, to, source)
        if key in self._cache:
            return self._cache[key]
        with self._lock:
            pairs = self.pairs()
            langs = sorted({a for a, b in pairs if b == to} | {to})
            sure = True
            if not source:
                source, sure = self.detect(text, langs)
            if source == to or not sure:
                out = {"from": source, "to": to, "text": None, "same": source == to, "unsure": not sure}
            else:
                if [source, to] not in pairs:
                    raise TranslateError("No model is installed for %s to %s." % (NAMES.get(source, source), NAMES.get(to, to)))
                tr, sp = self._model(source, to)
                parts = [p for p in SENTENCE.split(text) if p.strip()]
                res = tr.translate_batch([sp.encode(p, out_type=str) for p in parts], beam_size=2, max_decoding_length=256)
                out = {"from": source, "to": to, "text": " ".join("".join(r.hypotheses[0]).replace("\u2581", " ").strip() for r in res).strip(), "same": False, "unsure": False, "from_name": NAMES.get(source, source)}
            if len(self._cache) > 3000:
                self._cache.clear()
            self._cache[key] = out
            return out
