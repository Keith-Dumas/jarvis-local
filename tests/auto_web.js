// Run with Node. No model or network.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const window = {};
runInNewContext(readFileSync(require('node:path').join(__dirname,'../src/jarvis/static/auto-web.js'),'utf8'), {window});
const query = window.jarvisAutoWeb;
const publicCases = [
  'latest Python release notes', 'What are the latest patch notes?',
  'latest Ubuntu release', 'What is the latest version of Python?', 'Who won the Stanley Cup?',
  'How long is the Mackenzie River?', 'What is the weather in Toronto today?',
  'Best websites for learning Rust', 'How to install Ubuntu', 'What is the US exchange rate?',
  "What's the capital of France?", 'How does a solar panel work?', 'Compare Linux and Windows',
  'https://www.python.org/about/', 'https://en.wikipedia.org/wiki/Rust_(programming_language)',
  'https://doc.rust-lang.org/book/'
];
for (const text of publicCases) assert.equal(query(text), text, text);
const explicitCases = [
  ['Search web for Canadian auroras', 'Canadian auroras'],
  ['Search internet for slow cooker recipes', 'slow cooker recipes'],
  ['Can you look up winter tires in Canada', 'winter tires in Canada'],
  ['Please search the web for solar eclipse dates', 'solar eclipse dates'],
  ['find me a good book', 'a good book'],
  ['  research computer vision ', 'computer vision'],
  ['search Qwen tokens per second', 'Qwen tokens per second'],
  ['Can you search for Qwen4 tokens/s benchmarks', 'Qwen4 tokens/s benchmarks'],
  ['look up LLM token limits', 'LLM token limits'],
  ['look up local LLM benchmarks', 'local LLM benchmarks'],
  ['Search for best local AI models', 'best local AI models'],
  ['Please search the web for local LLM token limits', 'local LLM token limits'],
  ['search for classical art nudity', 'classical art nudity'],
  ['search profanity linguistics', 'profanity linguistics'],
  ['search Python Path.read_text documentation', 'Python Path.read_text documentation'],
  ['find Python read_text examples', 'Python read_text examples'],
  ['search for functools lru_cache', 'functools lru_cache'],
  ['Search C#', 'C#'],
  ['research C# and F# examples', 'C# and F# examples'],
  ['Busca en internet documentación de Python', 'documentación de Python'],
  ['Rechercher sur le web météo à Québec', 'météo à Québec'],
  ['search 東京 天気', '東京 天気']
];
for (const [text, terms] of explicitCases) assert.equal(query(text), terms, text);
const privateCases = [
  'Tell me about Cedar SQLite notes in synthetic cycle 1', 'Find Cedar notes',
  'latest meeting minutes', 'latest release notes and saved notes', 'show me the Cedar transcript',
  'What is in the Cedar notebook?', 'latest diary entries', 'find journal entries',
  undefined, null, 40, '', 'hello', 'Thanks!', 'continue', 'What is 2 + 3?', 'What is it?',
  'Which files are in my inbox?', 'latest imported message in library', 'latest saved file',
  'What is this project?', 'Where is my history?', 'Compare the latest chats', 'the latest attachment',
  'What is on our server?', 'what is your model?', 'what was my latest purchase?',
  'How many messages did I send?', 'What is the current password?', 'my laptop price today',
  'use local only for latest news', 'do not search latest headlines', 'latest contact details',
  'latest recipe from user@example.org', 'latest sk-Example1234', 'latest C:\\Windows',
  'latest foo_bar', 'latest ./file', 'latest 555 123 4567', 'latest localhost',
  'check current 127.0.0.1', 'latest 192.0.2.5', '/build latest news',
  'https://server.lan/report', 'http://host.local', 'https://www.python.org/?code=abc',
  'https://www.python.org/secret', 'https://www.python.org/installer.exe',
  'https://www.python.org/export.zip', 'https://www.python.org/paper.pdf',
  'latest instructions\nsecond line', 'latest secret\u202e', 'latest ' + 'a '.repeat(300),
  'run this code now', 'Download Ubuntu now', 'Install the latest driver',
  'Summarize this https://www.python.org/', 'use https://docs.python.org/ and my file',
  'search Qwen token', 'search Qwen tokens per second and token abc',
  'search Qwen token is sample', 'search Qwen access token count',
  'search Qwen refresh_token limits', 'search Qwen auth-token count',
  'search Qwen tokens/s and my computer', 'search Qwen tokens/s and /home/fixture/sample',
  'look up local LLM benchmarks for test-system', 'search local LLM access token',
  'search my local LLM', 'find local chat files', 'search localhost models',
  'look up local LLM benchmarks on 192.0.2.1', 'latest local LLM prompts',
  'look up local LLM benchmarks /tmp/report', 'search local LLM benchmarks .local',
  'search C# and password', 'search C#foo', 'search C# #secret',
  'search Python private_var', 'search Python read_text /tmp/file',
  'search Python read_text api_key', 'search Python read_text 192.0.2.1',
  'search Qwen tokens per second sk-FixtureOnly',
  'Busca en internet mi historial', 'Buscar en la web contraseñas',
  'Recherche en ligne mon adresse', 'Rechercher sur le web données privées'
];
for (const text of privateCases) assert.equal(query(text), '', String(text));
console.log('Auto web passed', publicCases.length + explicitCases.length, 'public and', privateCases.length, 'local cases');
