// Checks the rules in site/index.html: matching, places, duplicates and languages. Run by tests/run.py.
const fs = require('fs'), path = require('path');
const lines = fs.readFileSync(path.join(__dirname, '../site/index.html'), 'utf8').split('\n');
const from = lines.findIndex(x => x.startsWith('const $ =')), to = lines.findIndex(x => x.includes('new since the last visit, and hidden jobs'));
const page = new Function('localStorage', 'document', lines.slice(from, to).join('\n') + '\nreturn {prof, prefs, scoreJob, cleanLoc, placeText, jobKey, notEnglish, payText, estimateYears, cleanName};')({getItem: () => null, setItem(){}, removeItem(){}}, {documentElement: {dataset: {}}});

let bad = 0, n = 0;
const is = (what, got, want) => { n++; if (got !== want){ bad++; console.log(`WRONG  ${what}: got ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`) } };
const job = (title, location = '', countries = [], more = {}) => ({title, location, countries, company: 'Acme', skills: [], labels: [], minYears: null, posted: '', mode: 'onsite', type: 'permanent', ...more});
const finds = (role, title) => { page.prof.roles = [role]; return !!page.scoreJob(job(title)).roleHit };

for (const [role, title, want] of [
  ['frontend developer', 'Front-End Engineer', true], ['hr coordinator', 'Human Resources Coordinator', true], ['sdr', 'Sales Development Representative', true],
  ['software developer', 'Softwareentwickler (m/w/d)', true], ['data analyst', 'Analista de Dados Júnior', true], ['accountant', 'Comptable H/F', true],
  ['data analyst', 'Data Engineer', false], ['hr', 'Store Assistant Christchurch', false], ['sales development representative', 'Sales Associate', false],
  ['internship', 'Marketing Intern', true], ['internship', 'Werkstudent HR (m/w/d)', true], ['internship', 'Junior Developer', false], ['internship', 'Internal Auditor', false],
  ['new grad', 'Graduate Engineer', true], ['new grad', 'Test Engineer II – Stage Fluids', false]]) is(`"${role}" finds "${title}"`, finds(role, title), want);

for (const [loc, countries, want] of [
  ['DE Bamberg 220|Bürgermeister 1|96050|Bamberg|Germany|Bavaria', ['Germany'], 'Bamberg'], ['SG - Singapore', ['Singapore'], 'Singapore'], ['Gera, TH, DE', ['Germany'], 'Gera, TH'],
  ['Wilmington, DE', ['United States'], 'Wilmington, DE'], ['Toronto, Ontario, Canada', ['Canada'], 'Toronto, ON'], ['San Francisco, CA', ['United States'], 'San Francisco, CA'], ['New York, New York, United States', ['United States'], 'New York, NY'],
  ['US-OH-Toledo', ['United States'], 'Toledo, OH'], ['Remote - US', ['United States'], 'United States'], ['Stratford-upon-Avon, England, GB', ['United Kingdom'], 'Stratford-upon-Avon, England'], ['', [], 'Not stated']]) is(`place "${loc}"`, page.cleanLoc(job('x', loc, countries)).short, want);
for (const [n, want] of [['ABM UK', 'ABM UK'], ['HILLSIDE FOODS LTD', 'Hillside Foods Ltd'], ['NCC', 'NCC']]) is(`company ${n}`, page.cleanName(n), want);
for (const [role, title, want] of [['law', 'Legal Assistant', true], ['finance', 'Junior Financial Analyst', true], ['warehouse', 'Junior Storeperson', true], ['writer', 'Graduate Copywriter', true], ['new grad', 'Talent and Early Careers Partner', false], ['nurse', 'Data Analyst', false]]) is(`"${role}" finds "${title}"`, finds(role, title), want);
for (const [what, text, want] of [
  ['a degree is not work', 'Education\nBSc Statistics\nSep 2021 - Jun 2025', 0], ['a job is', 'Education\nBSc, 2021 - 2024\nExperience\nAnalyst, Acme\nJan 2024 - Jan 2025', 1],
  ['degree named on the line', 'Analyst, Acme, Jan 2024 - Jan 2025\nUniversity of Leeds 2020 - 2023', 1], ['stated in words', '1 year of experience as an analyst intern', 1], ['nothing said', 'Skills: SQL', 0]]) is(`years: ${what}`, page.estimateYears(text), want);

page.prefs.countries = ['Germany', 'United Kingdom'];
is('country shown when several are searched', page.placeText(job('x', 'Gera, TH, DE', ['Germany'])), 'Gera, TH, Germany');
is('not for England', page.placeText(job('x', 'Hessle, England, GB', ['United Kingdom'])), 'Hessle, England');

const key = (t, l) => page.jobKey(job(t, l));
is('same title, other case', key('Data  Analyst!'), key('data analyst'));
is('the town in the title does not make a new job', key('Risk Apprentice - Edinburgh', 'Edinburgh') === key('Risk Apprentice - Leeds', 'Leeds, England'), true);
is('a speciality in the title does', key('Engineer - Payments', 'Leeds') === key('Engineer - Fraud', 'Leeds'), false);
is('Japanese titles are not all the same', key('営業担当') === key('人事担当'), false);

for (const [title, want] of [['Kundenberater (m/w/d)', true], ['Sales Manager (m/w/d)', false], ['Comptable H/F', true], ['Account Executive, Early Stage', false], ['Cleaner | York | 30 hours per week', false], ['インサイドセールス担当', true], ['Auxiliar de Vendas', true]]) is(`not English: "${title}"`, page.notEnglish(job(title)), want);
is('pay shown once', page.payText('£26k–26k/yr'), '£26k/yr');

console.log(`page: ${n - bad} of ${n} right`);
process.exit(bad ? 1 : 0);
