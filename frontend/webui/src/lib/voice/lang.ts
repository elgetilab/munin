/**
 * German or English? A stop-word count, enough for a spoken sentence or two.
 * Returns null when the text gives no sign either way.
 */

const DE = new Set([
  'der', 'die', 'das', 'und', 'ist', 'nicht', 'ich', 'du', 'wir', 'sie', 'ein', 'eine', 'einen',
  'mit', 'auf', 'für', 'von', 'zu', 'den', 'dem', 'des', 'im', 'wie', 'was', 'wo', 'warum',
  'kannst', 'kann', 'bitte', 'auch', 'noch', 'oder', 'aber', 'mir', 'mich', 'sind', 'hat',
  'habe', 'gibt', 'es', 'dass', 'über', 'bei', 'nach', 'welche', 'welcher', 'zum', 'zur',
]);

const EN = new Set([
  'the', 'and', 'is', 'are', 'not', 'i', 'you', 'we', 'they', 'a', 'an', 'with', 'on', 'for',
  'of', 'to', 'in', 'how', 'what', 'where', 'why', 'can', 'could', 'please', 'also', 'or',
  'but', 'me', 'my', 'it', 'that', 'this', 'have', 'has', 'there', 'about', 'which', 'do',
  'does', 'be', 'from', 'at', 'by', 'tell', 'show',
]);

export function guessLang(text: string): 'de' | 'en' | null {
  let de = /[äöüß]/i.test(text) ? 1 : 0;
  let en = 0;
  for (const word of text.toLowerCase().match(/\p{L}+/gu) ?? []) {
    if (DE.has(word)) de++;
    if (EN.has(word)) en++;
  }
  if (de === en) return null;
  return de > en ? 'de' : 'en';
}
