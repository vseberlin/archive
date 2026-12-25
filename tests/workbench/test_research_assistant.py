"""Synthetic workbench checks. Real account access is never required by tests."""
import json
from contextlib import nullcontext
from types import SimpleNamespace
import subprocess
from unittest.mock import patch, MagicMock

from django.test import SimpleTestCase, RequestFactory
from django.urls import reverse

from archive_research.web.research import photo_leads, photo_study, research_assistant as assistant
from archive_research.web.history import study_findings as study
from archive_research.web.ui import study_view


class ResearchAssistantTests(SimpleTestCase):
    def setUp(self):
        self.payload = dict(action='assist',revision=0,plan=study.PLAN,goals=['Gerät','Verwendung'],
                            sources=[dict(id='private-key',revision='rev',note='Prüfautomat · Typ F 345')],focus='')
        self.one = dict(question='Welche Funktion hatte der Prüfautomat?',reason='Technische Zeichnung suchen.',
                        queries=['Prüfautomat'],quotes=[[1,'Prüfautomat']])
        self.result = dict(leads=[self.one])

    def test_device_noun_from_configured_title_is_an_independent_local_lead(self):
        title = 'Messbrücke Q 321, Gesamtansicht, Foto 1964'
        meta = dict(title=title,description='Messbrücke Q321. Besteller: Mertens. Abteilung: TA5.')
        leads = photo_leads.extract(meta,[dict(input='ocr',text='AB 879',id='private')])
        self.assertIn(('Motiv','Messbrücke'),[(l['role'],l['term']) for l in leads])
        self.assertEqual(assistant.brief(dict(kind='Foto',caption=title,leads=leads)),
                         'Abteilung TA5 · Gesamtansicht · Foto 1964')
        private = 'Müller IS12345'
        self.assertEqual(assistant.brief(dict(kind='Foto',caption=private,
                         leads=photo_leads.extract(dict(title=private)))), '')
        for title in ('Unbekanntes Gerät', 'Vermutlich Messbrücke Q 321', 'Besteller: Privat Q 321'):
            self.assertFalse(any(l['role']=='Motiv' for l in photo_leads.extract(dict(title=title))))

    def test_shorter_search_keeps_codes_and_does_not_remove_exclusions(self):
        self.assertEqual(photo_study._shorter_queries('G 944 Pumpgestell Vorderansicht 537'),
                         ['G 944','Pumpgestell','Vorderansicht'])
        self.assertEqual(photo_study._shorter_queries('"TAM 2" Maschinenbau'),['"TAM 2"','Maschinenbau'])
        for q in ('"G 944"', 'G 944', 'G 944 -Aufbau','A OR Begriff'):
            self.assertEqual(photo_study._shorter_queries(q),[])

    def test_only_reviewed_text_leaves_local_context(self):
        state = study.initial()
        resolve = lambda k:dict(revision='rev',text='private description',title='private inventory')
        packet = assistant.packet(self.payload,resolve,state)
        self.assertEqual(packet,dict(goals=state['goals'],focus='',notes=['Prüfautomat · Typ F 345']))
        with patch.object(assistant,'_invoke',return_value=self.result) as invoke:
            self.assertEqual(assistant.suggest(packet), (dict(self.result,rejected=0),200))
            self.assertNotIn('private',invoke.call_args.args[0])
        for bad in [dict(self.payload,goals=['Ort']),dict(self.payload,sources=[]),
                    dict(self.payload,model='other'),dict(self.payload,sources=self.payload['sources']*2)]:
            with self.assertRaises(ValueError):
                assistant.packet(bad,resolve,state)
        with self.assertRaises(ValueError):
            assistant.packet(self.payload,lambda k:dict(revision='changed'),state)
        state['ignored']={'private-key':{'revision':'rev'}}
        with self.assertRaises(ValueError):
            assistant.packet(self.payload,resolve,state)

    def test_no_automatic_adoption_or_retry(self):
        self.enterContext(patch.object(study_view,'shell_context',return_value=dict(workbench_enabled=True)))
        self.enterContext(patch.object(photo_study.authored,'enabled',return_value=True))
        self.enterContext(patch.object(study_view.transaction,'atomic',return_value=nullcontext()))
        self.enterContext(patch.object(study_view,'connections',MagicMock()))
        self.enterContext(patch.object(study,'plan'))
        self.enterContext(patch.object(photo_study.authored,'Journal')).return_value.read.return_value=b''
        self.enterContext(patch.object(photo_study,'current_evidence',return_value=lambda k:dict(revision='rev')))
        commit=self.enterContext(patch.object(study,'commit'))
        invoke=self.enterContext(patch.object(assistant,'_invoke',return_value=self.result))

        def post(data):
            request=RequestFactory().post(reverse('study'),data,content_type='application/json')
            request.user=SimpleNamespace(is_authenticated=True,is_staff=True)
            return study_view.study(request)

        self.assertEqual(post(dict(self.payload,revision=1)).status_code,409)
        invoke.assert_not_called()
        response=post(self.payload)
        self.assertEqual(json.loads(response.content),dict(self.result,rejected=0))
        self.assertEqual(response['Cache-Control'],'no-store')
        invoke.assert_called_once()
        invoke.side_effect=subprocess.TimeoutExpired('codex',90)
        self.assertEqual(post(self.payload).status_code,503)
        self.assertEqual(invoke.call_count,2)
        commit.assert_not_called()

    def test_invalid_and_unbound_suggestions_are_rejected(self):
        mixed = dict(leads=[self.one,dict(self.one,quotes=[[1,'invented']])])
        with patch.object(assistant,'_invoke',return_value=mixed):
            self.assertEqual(assistant.suggest(dict(notes=['Prüfautomat'])),(dict(self.result,rejected=1),200))
        for change in (dict(quotes=[]),dict(quotes=[[1,'invented']]),dict(quotes=[[2,'a']]),
                       dict(quotes=[[True,'a']]),dict(queries=['']),dict(action='save')):
            with self.assertRaises(ValueError):
                assistant.checked_lead(dict(self.one,**change),['Prüfautomat'])

    def test_chatgpt_only_and_no_tool_events(self):
        login=self.enterContext(patch.object(assistant.subprocess,'run'))
        login.return_value=SimpleNamespace(returncode=0,stdout='API key',stderr='')
        popen=self.enterContext(patch.object(assistant.subprocess,'Popen'))
        with self.assertRaises(ValueError):
            assistant._invoke('data')
        popen.assert_not_called()
        login.return_value.stdout='Logged in using ChatGPT'
        events=[dict(type='turn.started'),dict(type='item.completed',item=dict(type='command_execution')),
                dict(type='item.completed',item=dict(type='agent_message',text=json.dumps(self.result))),
                dict(type='turn.completed')]
        proc=popen.return_value.__enter__.return_value
        proc.returncode=0
        proc.communicate.return_value=('\n'.join(map(json.dumps,events)),None)
        with patch.dict(assistant.os.environ,{'OPENAI_API_KEY':'fake','CODEX_API_KEY':'fake'}):
            with self.assertRaises(ValueError):
                assistant._invoke('data')
        self.assertFalse({'OPENAI_API_KEY','CODEX_API_KEY'} & popen.call_args.kwargs['env'].keys())
        cmd=popen.call_args.args[0]
        for arg in ('--ephemeral','read-only','forced_login_method="chatgpt"','features.shell_tool=false'):
            self.assertIn(arg,cmd)
