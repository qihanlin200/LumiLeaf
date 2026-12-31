"""Offline cases for evidence packets, order inversion and verified replay."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.research_eval.context50 import load, save
from scripts.research_eval.context50 import quality as q
from scripts.research_eval.context50.quality_report import aggregate, dimensions, render, total


def review(points):
    return dict(task=[points]*4, facts=points*2, evidence=8, logic=8, utility=8,
                notes=["<script>alert(0)</script>"]*5,
                checks=[dict(claim="样例", page="P03:4", status="支持", reason="有据")])


class QualityTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.out=self.base/"out"
        save(self.base/"batch.json",{"cases":["J1"]})
        self.rows=[dict(system=side, path=str(self.base/f"{i}.md"),sha256=str(i),
                        answer=f"草稿{i} [P03:4]", refs=["P03:4"], invalid=[],
                        coverage=i*100,verdict="PASS",calls=1,seconds=2.0,
                        input_tokens=500,output_tokens=100,cached_input_tokens=400) for i,side in enumerate(q.SIDES)]
        self.data=dict(question="示例",criteria=q.SEMANTIC["J1"],pages={"P03:4":"来源"})
        self.pairs={"J1":(self.rows,self.data)}
        self.runs=[dict(model="fixture",effort="low",case="J1",turn=t,usage={},
                        judgment={"A":review(4-t),"B":review(1+t)}) for t in range(2)]

    def test_subset_does_not_require_or_score_other_answers(self):
        batch = {"cases":["H5","J1"], "files":{}}
        with patch.object(q.live, "validate", return_value=batch), \
                patch.object(q.live, "verify", return_value=True), \
                patch.object(q, "paper_pages", return_value={q.page_id(*map(int, a.split("."))): "本页"
                                                            for a in q.INDEX["H5"]["anchors"]}), \
                patch.object(q, "answer", return_value={"refs":[]}) as answer:
            self.assertEqual(list(q.prepare(self.base, {}, ["H5"])), ["H5"])
            self.assertEqual([c.args[2] for c in answer.call_args_list], ["H5", "H5"])
            for ids in (["H5","H5"], ["A1"], []):
                with self.assertRaises(ValueError):
                    q.prepare(self.base, {}, ids)
            with self.assertRaises(ValueError):
                q.prepare(self.base, {"J1":self.base}, ["H5"])

    def test_weights_and_fractional_tasks(self):
        self.assertEqual(list(q.WEIGHTS.values()),[30,25,20,15,10])
        ideal=dict(task=[4]*4, facts=10, evidence=10, logic=10, utility=10)
        self.assertEqual(total(dimensions(ideal)),100)
        self.assertEqual(total(dimensions(dict(ideal,task=[4,4,2,4]))),96.25)
        self.assertEqual(total(dimensions(dict(ideal,utility=0))),90)

    def test_citation_ranges_width_and_bounds(self):
        text, refs, bad=q.citations("［P02:20］[P07:26–27] 【P07:26】 [P01:9999] [P01:2-1]")
        self.assertEqual(refs,["P02:20","P07:26","P07:27"])
        self.assertEqual(len(bad),2)
        self.assertIn("[P07:26][P07:27]",text)

    def test_no_identity_metadata_in_prompt(self):
        inputs=[q.messages(self.rows,self.data,t) for t in (0,1)]
        for msgs in inputs:
            for name in q.SIDES:
                self.assertNotIn(name,str(msgs))
            self.assertNotIn("coverage",str(msgs))
        a,b=[json.loads(m[1]["content"]) for m in inputs]
        self.assertEqual(a["answers"]["A"],b["answers"]["B"])
        self.assertEqual(a["pages"],b["pages"])

    def test_invert_second_order_and_ignore_legacy_coverage(self):
        result=aggregate(self.pairs,self.runs)
        x,y=result["rows"]
        self.assertEqual(x["task"],[3]*4)
        self.assertEqual(y["task"],[2]*4)
        self.assertGreater(x["quality"],y["quality"])
        self.assertEqual(x["tokens"],600)
        self.assertEqual(x["cache"],80)
        self.assertTrue(result["comparisons"][0]["reversal"])
        self.assertEqual(x["quality"],sum(x["turns"])/2)
        self.assertEqual(result["wins"],[1,0,0])
        self.assertTrue(all(c["cited"] for c in x["checks"]))

    def test_missing_duplicate_and_mixed_judgments(self):
        for rows in (self.runs[:1], self.runs+[self.runs[0]], [self.runs[0],dict(self.runs[1],model="changed")]):
            with self.assertRaises(ValueError):
                aggregate(self.pairs,rows)

    def test_no_scores_for_bad_verdict_or_invented_page(self):
        for bad in ({"task":[True,1,2,3]},{"facts":11},{"notes":["a"]},{"checks":[]},
                    {"checks":[dict(claim="a",reason="b",status="支持",page="P08:7")]}):
            with self.assertRaises(ValueError):
                q.check_review(dict(A=dict(review(2),**bad),B=review(3)),self.data["pages"])

    def test_unlocated_support_is_unverified_and_retains_original(self):
        obj = dict(A=review(4), B=review(3))
        obj["A"]["checks"][0]["page"] = None
        row = q.check_review(obj, self.data["pages"])["A"]
        self.assertEqual(row["checks"][0]["status"], "待核")
        self.assertEqual(row["checks"][0]["reported_status"], "支持")
        self.assertEqual(dimensions(row), dimensions(review(4)))

    def test_replay_checks_hash_does_not_call_model_and_escapes_html(self):
        for j in self.runs:
            token=q.native.content_id(q.messages(self.rows,self.data,j["turn"]))
            folder=self.out/"judgments"/f'J1-{j["turn"]+1}'
            run=dict(input_hash=token,model=j["model"],usage={},effort="low",seconds=1,
                     response=json.dumps(j["judgment"]))
            save(folder/"started.json",dict(input_hash=token,model=j["model"]))
            save(folder/"result.json",dict(run,digest=q.native.content_id(run)))
        with patch.object(q.native,"runtime",side_effect=AssertionError("network")):
            js=q.evaluate(self.base,self.out,self.pairs,1,False)
            render(self.base,self.out,self.pairs,js,{})
            html=(self.out/"index.html").read_text()
            self.assertNotIn("<script>alert",html)
            self.assertIn("P03.pdf#page=4",html)
            self.assertEqual(load(self.out/"report.json")["wins"],[1,0,0])
            self.rows[0]["answer"]+="changed"
            with self.assertRaises(ValueError):
                q.evaluate(self.base,self.out,self.pairs,1,False)

    def test_incomplete_call_never_reissued(self):
        (self.out/"judgments/J1-1").mkdir(parents=True)
        (self.out/"judgments/J1-2").mkdir()
        runtime=({"model":"deepseek-flash"},"unused",None,None,lambda:True)
        with patch.object(q.native,"preflight",return_value=(["J1"],[])), \
                patch.object(q.native,"runtime",return_value=runtime), \
                patch("lumileaf.services.network.complete",side_effect=AssertionError("network")):
            with self.assertRaisesRegex(ValueError,"禁止自动重发"):
                q.evaluate(self.base,self.out,self.pairs,1,True)
