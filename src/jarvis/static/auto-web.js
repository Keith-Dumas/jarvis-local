// Auto web only considers the current, newly composed line. Do not pass history,
// generated suggestions, file contents or restored drafts to this classifier.
// It makes no network requests. The composer previews its exact choice before Send.
window.jarvisAutoWeb = function jarvisAutoWeb(value) {
  if (typeof value !== 'string' || value.length > 480 || /[\p{C}\u2028\u2029]/u.test(value)) return '';
  const line = value.trim()
    .replace(/^(?:(?:could|would|can|will) you (?:please )?|please )(?=(?:search|look up|find|browse|research|check|tell me|show me|compare|verify)\b)/i, '');
  if (!line || /^(?:[\/\\~!$]|[{[])/u.test(line)) return '';
  const explicit = line.match(/^(?:please\s+)?(?:search(?: (?:the )?web| online| (?:the )?internet)?(?: for)?|look up|google|find(?: me)?|research|browse(?: the web)?(?: for)?|busca(?:r)? en (?:internet|la web)|recherche(?:r)? (?:sur (?:internet|le web)|en ligne))\s+(.+)$/i);
  // Recognize public technical terms only after a deliberate search request.
  // Check the original text for secrets and local requests. Never rewrite the
  // actual query or remove a bare token, arbitrary identifier or URL fragment.
  let syntax = line;
  // "Local" usually points to the user's machine. Only accept a complete,
  // explicit public model comparison, never a free-form suffix or identifier.
  const localModelQuery = explicit && /^(?:(?:latest|best|fastest) )?local (?:llms?|language models?|ai models?)(?: (?:benchmarks?|comparisons?|tokens per second|token limits?|reviews?|rankings?))?[?.!]?$/i.test(explicit[1].trim());
  if (!localModelQuery && /\blocal\b/i.test(line)) return '';
  if (explicit) {
    if (/\b(?:access|session|auth|refresh|credential|api)[ _-]?tokens?\b/i.test(line)) return '';
    if (/^(?:please\s+)?(?:busca|recherche)/i.test(line) &&
        /\b(?:mi|mis|nuestros?|nuestras?|contraseñas?|cuenta|privad[ao]s?|mensajes?|correo|dirección|mon|ma|mes|notre|nos|mot de passe|compte|confidentiel|adresse|courriel|privée?s?)(?!\p{L})/iu.test(line)) return '';
    syntax = line.replace(/\b[cf]#(?=$|\s|[?.,!](?:\s|$))/gi, 'language');
    if (/\b(?:llms?|qwen\d*|gpt|llama|gemma|mistral|deepseek|claude|tokenizer|inference|language models?)\b/i.test(line)) {
      syntax = syntax.replace(/\btokens?(?:\s+per\s+(?:second|minute)|\/(?:s|sec)|\s+(?:throughput|count|limits?|budget|window))\b/gi, 'metric');
    }
    if (/\b(?:python|pathlib|functools|asyncio)\b/i.test(line)) {
      syntax = syntax.replace(/\b(?:read_text|write_text|read_bytes|write_bytes|lru_cache|cached_property|create_task|run_in_executor)\b/g, 'symbol');
    }
  }
  // Keep ambiguous, private and action-oriented requests on the local route.
  // Explicit web search remains available with a separate public query.
  if (/[<>{}@\\\x60]|[A-Za-z0-9_+=-]{32,}|\b\d{7,}\b|(?:\d[\s().+-]*){9,}/u.test(line) ||
      /\b(?:my|we|our|ours|mine|you|your|his|her|their|personal|earlier|previous|above|below|private|confidential|jarvis(?:inbox)?|inbox|workspace|archives?|chats?|contacts?|inboxes|messages?|histories|history of (?:my|our)|conversations?|imported|attachments?|folder|clipboard|stored|computer name|username|account|device id|home network|localhost|passwords?|passphrases?|passwd|secret|credentials?|api[ _-]?key|cookies?|ssn|address|dm|ssh|sudo|bearer|authorization|offline)\b/i.test(line) ||
      /\btokens?\b/i.test(syntax) ||
      /\b(?:do not|don't|never|without|no)\s+(?:use\s+|using\s+|the\s+)?(?:search|look|web|browse|internet|online|external|network)/i.test(line) ||
      /\b(?:don't|do not|avoid|skip|no web|local only)\b/i.test(line) ||
      /\b(?:\d{1,3}\.){3}\d{1,3}\b|(?:^|\s)(?:~?\/|\.\.?\/|\w:\/)|\.(?:lan|local|internal|home|corp|onion)\b/i.test(line)) return '';
  // A standalone HTTPS link goes directly to the text reader. Never auto-send
  // URL parameters, opaque identifiers or a separate accompanying draft.
  if (/^https:\/\//i.test(line)) {
    if (!/^https:\/\/(?:[a-z0-9-]+\.)+[a-z]{2,63}(?:\/[a-z0-9._~()/-]*)?$/i.test(line) ||
        /\/(?:download|auth|reset|invite|login|share|signed|session|verify)(?:\/|$)|\.(?:zip|tar|gz|rar|7z|xz|pdf|docx?|xlsx?|pptx?|exe|dmg|msi|deb|rpm|apk|mp[34]|mov|mkv|gif|png|jpe?g|webp|svg|iso|bin|gguf|safetensors|js|wasm)$/i.test(line)) return '';
    return line;
  }
  if (/[:/=%#&]|(?:^|\s)\w+_\w+|(?:^|\s)(?:i|i['’]m|i['’]ve|i['’]d)\b/i.test(syntax) ||
      /\b(?:delete|save|execute|upload|send|connect|modify|log in|sign in|remember|summarize this|write|draft|debug|translate|rewrite|create|code me)\b/i.test(line)) return '';
  if (/\b(?:that|these|this|those|the last|the most recent|saved|open|uploaded|imported|the)\s+(?:project|library|build|chat|document|file|message|agent|computer|machine|profile|device|history|pc|laptop)s?\b/i.test(line) ||
      /\b(?:sk-|gh[pousr]_|github_pat_|hf_|xox[baprs]-|AKIA|AIza)[\w.-]{8,}/i.test(line) ||
      /(?:\+?\d[\s().+-]*){7,}/.test(line)) return '';
  if (/^(?:please )?(?:download|install|build|open|run|start|stop|check (?:the )?(?:logs|files|inbox|server))\b/i.test(line)) return '';
  // Named notes often refer to local material, even without the word "my".
  // Keep public release notes searchable without treating all notes as public.
  const subject = line.replace(/\b(?:release|patch) notes?\b/gi, '');
  if (/\b(?:notes?|notebooks?|diar(?:y|ies)|meeting minutes|transcripts?|journal entries)\b/i.test(subject)) return '';
  if (explicit) return explicit[1].trim();
  // A reply-format instruction can make even "2 + 3" look factual. Match
  // the whole calculation so units, products and questions about rates stay public.
  const calculation = line.toLowerCase().replace(/\s+/g, ' ')
    .replace(/^(?:what is|what['’]s|how much is|what does) /, '')
    .replace(/[?.,!;]? (?:please )?(?:(?:give|reply|respond|answer)(?: with)? )?(?:(?:just|only) )?(?:(?:the|a) )?(?:number|answer|result)(?: only)?(?:,? please)?[.!]?$/, '')
    .replace(/\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)\b/g, '0')
    .replace(/\b(?:plus|minus|times|multiplied by|divided by|over|modulo|to the power of|percent of)\b/g, '+')
    .replace(/[()]/g, '').replace(/\s+/g, ' ').trim();
  if (/^[+-]?\d+(?:\.\d+)?(?: ?[+*×÷−x-] ?[+-]?\d+(?:\.\d+)?)+(?: equal)?[?!.]?$/.test(calculation)) return '';
  const fresh = /\b(?:latest|today(?:['’]s)?|tonight|tomorrow|yesterday|now|recent(?:ly)?|current(?:ly)?|upcoming|live|breaking|newest|this (?:week|season|month|year)|news|weather|forecast|stock price|exchange rate|standings|schedule|release date|opening hours|changelog|documentation|sources|reviews|results|headlines|prices)\b/i;
  const factual = /^(?:(?:who|when|where|which|what|why) (?:is|are|was|were|did|does|has|won|makes|causes|happened)|(?:who|when|where|what|how)['’]s|how (?:many|much|old|fast|long|tall|far|does|did|to)|compare|best|tell me about|show me|verify|fact[- ]check)\s+.{3,}/i;
  if (/^(?:hi|hello|hey|thanks?|ok(?:ay)?|continue|what (?:is|are) (?:it|this|that|these|those|they)|what (?:now|next)|how (?:are|about)|who (?:is|are) (?:he|she|they)|why (?:is|does) (?:it|this|that))\b/i.test(line)) return '';
  if (/^(?:what|how|where|when|who)(?:['’]s| is| are| was| did| about) (?:this|that|it|next|here|there|he|she|they|his|her|mine|our|your|its)\b/i.test(line) ||
      !/[a-z]{2,}/i.test(line.replace(/^(?:what is|what['’]s|how much is)\s+/i, ''))) return '';
  return fresh.test(line) || factual.test(line) ? line : '';
};
