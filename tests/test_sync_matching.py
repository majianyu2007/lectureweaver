
from lectureweaver.kb import dumps
from lectureweaver.schedule import TermCalendar
from lectureweaver.sync import build_lectures
from datetime import date

from conftest import make_course

CAL = TermCalendar("2026-2027-1", date(2026, 9, 7), 20)


def add_tt(kb, cid, weekday, a, b, weeks="1" * 20, room="A101", raw=None):
    kb.x("INSERT INTO timetable(id,course_id,term,class_id,weekday,start_period,end_period,weeks,weeks_label,room,teacher,raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
         f"tt{weekday}{a}{room}", cid, "2026-2027-1", "202620279999990001", weekday, a, b, weeks, "", room, "张老师", dumps(raw or {}))


def add_rec(kb, cid, rid, start, end, seg, group, week="7", room="A101"):
    raw = {"startTime": start, "endTime": end, "week": week}
    kb.x("INSERT INTO recordings(id,course_id,name,start_time,end_time,week,weekday,segment,room,course_table_detail_id,raw) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
         rid, cid, rid, start, end, int(week) if week else None, None, seg, room, group, dumps(raw))


def test_groups_periods_and_matches_timetable(kb):
    cid = make_course(kb)
    add_tt(kb, cid, 2, 3, 4)
    add_rec(kb, cid, "a", "2026-10-20 10:09:00", "2026-10-20 10:55:00", 3, "G1")
    add_rec(kb, cid, "b", "2026-10-20 11:04:00", "2026-10-20 11:50:00", 4, "G1")
    build_lectures(kb, "2026-2027-1", CAL)
    ls = kb.q("SELECT * FROM lectures")
    assert len(ls) == 1
    l = ls[0]
    assert (l["id"], l["week"], l["start_period"], l["end_period"], l["match_status"]) == ("2026-10-20_1234567_p3-4", 7, 3, 4, "matched")
    # re-running keeps the id and does not duplicate
    build_lectures(kb, "2026-2027-1", CAL)
    assert [r["id"] for r in kb.q("SELECT id FROM lectures")] == ["2026-10-20_1234567_p3-4"]


def test_missing_week_is_computed_and_noted(kb):
    cid = make_course(kb)
    add_tt(kb, cid, 2, 3, 4)
    add_rec(kb, cid, "a", "2026-10-20 10:09:00", "2026-10-20 10:55:00", 3, "G1", week=None)
    build_lectures(kb, "2026-2027-1", CAL)
    l = kb.q1("SELECT * FROM lectures")
    assert l["week"] == 7
    assert "按校历推算" in l["match_note"]
    assert "缺少第4节" in l["match_note"]


def test_same_period_twice_is_kept_not_deduplicated(kb):
    cid = make_course(kb)
    add_tt(kb, cid, 2, 3, 4)
    add_rec(kb, cid, "a", "2026-10-20 10:09:00", "2026-10-20 10:55:00", 3, "G1")
    add_rec(kb, cid, "a2", "2026-10-20 10:09:30", "2026-10-20 10:55:00", 3, "G1")
    build_lectures(kb, "2026-2027-1", CAL)
    roles = {r["id"]: r["role"] for r in kb.q("SELECT id, role FROM recordings")}
    assert sorted(roles.values()) == ["alternate", "primary"]
    assert "多条录像" in kb.q1("SELECT match_note FROM lectures")["match_note"]


def test_unscheduled_and_adhoc(kb):
    cid = make_course(kb)
    add_tt(kb, cid, 2, 3, 4)
    # Saturday make-up class: not in timetable
    add_rec(kb, cid, "s", "2026-10-24 08:00:00", "2026-10-24 08:45:00", 1, "G9")
    # 44-second manual clip right after 3-4节 on 10-20
    add_rec(kb, cid, "a", "2026-10-20 10:09:00", "2026-10-20 11:50:00", 3, "G1")
    add_rec(kb, cid, "clip", "2026-10-20 11:51:00", "2026-10-20 11:51:44", None, None)
    build_lectures(kb, "2026-2027-1", CAL)
    st = {r["id"]: (r["match_status"], r["match_note"]) for r in kb.q("SELECT * FROM lectures")}
    sat = next(v for k, v in st.items() if k.startswith("2026-10-24"))
    assert sat[0] == "unscheduled" and "找不到对应时段" in sat[1]
    clip = next(v for k, v in st.items() if "_g" in k)
    assert clip[0] == "unscheduled" and "临时录制" in clip[1] and "2026-10-20_1234567_p3-4" in clip[1]


def test_ambiguous_slots(kb):
    cid = make_course(kb)
    add_tt(kb, cid, 2, 3, 4, room="A")
    add_tt(kb, cid, 2, 3, 4, room="B")
    add_rec(kb, cid, "a", "2026-10-20 10:09:00", "2026-10-20 10:55:00", 3, "G1", room="C")
    build_lectures(kb, "2026-2027-1", CAL)
    assert kb.q1("SELECT match_status FROM lectures")["match_status"] == "ambiguous"


def test_manual_confirmation_survives_resync(kb):
    cid = make_course(kb)
    add_rec(kb, cid, "a", "2026-10-20 10:09:00", "2026-10-20 10:55:00", 3, "G1")
    build_lectures(kb, "2026-2027-1", CAL)
    kb.x("UPDATE lectures SET match_status='manual', match_note='用户确认'")
    kb.db.commit()
    build_lectures(kb, "2026-2027-1", CAL)
    l = kb.q1("SELECT * FROM lectures")
    assert (l["match_status"], l["match_note"]) == ("manual", "用户确认")


def test_rerunning_a_stage_refreshes_later_stages(kb, monkeypatch):
    from lectureweaver.pipeline import Pipeline, StageResult
    from conftest import make_lecture

    make_lecture(kb, make_course(kb))
    ran = []
    pipe = Pipeline(kb, log=lambda m: None, force={"transcript"})
    for st in ("details", "transcript", "visual", "packet"):
        monkeypatch.setattr(pipe, f"stage_{st}", lambda lec, work, st=st: ran.append(st) or StageResult("done"))
    pipe.run(kb.q1("SELECT * FROM lectures"))
    assert ran == ["transcript", "visual", "packet"]
    ran.clear()
    Pipeline.run(pipe.__class__(kb, log=lambda m: None), kb.q1("SELECT * FROM lectures"))
    assert ran == []


def test_assigning_a_clip_removes_the_empty_lecture_for_good(kb):
    import argparse

    from lectureweaver.commands import cmd_lecture_assign
    from lectureweaver.select import Filters, select_lectures

    cid = make_course(kb)
    add_tt(kb, cid, 2, 3, 4)
    add_rec(kb, cid, "a", "2026-10-20 10:09:00", "2026-10-20 11:50:00", 3, "G1")
    add_rec(kb, cid, "clip", "2026-10-20 11:51:00", "2026-10-20 11:51:44", None, None)
    build_lectures(kb, "2026-2027-1", CAL)
    main = "2026-10-20_1234567_p3-4"
    cmd_lecture_assign(argparse.Namespace(json=False, recording="clip", lecture=main))
    kb.db.commit()
    assert [r["id"] for r in kb.q("SELECT id FROM lectures")] == [main]
    build_lectures(kb, "2026-2027-1", CAL)  # re-sync keeps the merge and the lecture's own times
    l = kb.q1("SELECT * FROM lectures WHERE id=?", main)
    assert [r["id"] for r in kb.q("SELECT id FROM lectures")] == [main]
    assert (l["start_period"], l["end_time"]) == (3, "11:50")
    assert {r["lecture_id"] for r in kb.q("SELECT lecture_id FROM recordings")} == {main}
    assert [r["id"] for r in select_lectures(kb, Filters())] == [main]


def test_ready_filter_lists_processed_lectures_without_notes(kb):
    from conftest import make_lecture
    from lectureweaver import notes as N
    from lectureweaver.select import Filters, select_lectures

    cid = make_course(kb)
    a = make_lecture(kb, cid)
    b = make_lecture(kb, cid, lid="2026-10-22_1234567_p1-2", date="2026-10-22")
    assert [r["id"] for r in select_lectures(kb, Filters(ready=True))] == [a, b]
    N.save(kb, N.get_or_create(kb, "lecture", a), "# 拷贝\n\n读完返回 -1 {t 10:10:00}\n", {})
    assert [r["id"] for r in select_lectures(kb, Filters(ready=True))] == [b]


class _FakeYlb:
    def __init__(self, courses, recs):
        self._courses = courses
        self._recs = recs

    def recent_terms(self, previous=8):
        return [{"id": "2026-2027-1", "schoolYear": "2026-2027", "term": "1", "startDate": "2026-09-07"}]

    def now_term(self):
        return self.recent_terms()[0]

    def recording_courses(self, school_year, term_no):
        return self._courses

    def all_recordings(self, class_ids, school_year, term_no, weeks=None):
        return self._recs.get(class_ids, [])


class _FakeEhall:
    def __init__(self, raw=None, fail=False):
        self._raw = raw
        self._fail = fail

    def timetable_raw(self, term_code):
        if self._fail:
            raise RuntimeError("ehall timeout")
        return self._raw


class _FakeSession:
    def __init__(self, ylb, ehall):
        self._ylb = ylb
        self._ehall = ehall

    def ylb(self):
        return self._ylb

    def ehall(self):
        return self._ehall


def test_sync_reconciles_ylb_course_to_official_and_prevents_recurrence(kb):
    import time

    from lectureweaver import learning as L
    from lectureweaver.sync import sync

    ylb_courses = [
        {"courseId": "2151223", "courseName": "概率论与数理统计", "classIds": "202620271215122320", "teacherNames": "胡小宁"},
    ]
    ylb_recs = {
        "202620271215122320": [
            {
                "id": "rec1",
                "videoInfoName": "第5节",
                "startTime": "2026-12-07 13:59:00",
                "endTime": "2026-12-07 14:44:00",
                "week": 14,
                "weekDay": "星期一",
                "segment": 5,
                "classroomName": "N8101",
                "teacherNames": "胡小宁",
                "taskId": "t1",
                "courseTableId": "ct1",
                "courseTableDetailId": "GRP14",
            },
            {
                "id": "rec2",
                "videoInfoName": "第6节",
                "startTime": "2026-12-07 14:54:00",
                "endTime": "2026-12-07 15:39:00",
                "week": 14,
                "weekDay": "星期一",
                "segment": 6,
                "classroomName": "N8101",
                "teacherNames": "胡小宁",
                "taskId": "t2",
                "courseTableId": "ct1",
                "courseTableDetailId": "GRP14",
            },
        ]
    }
    ehall_raw = {
        "calendar": [{"XQKSRQ": "2026-09-07", "ZZC": 20}],
        "periods": [],
        "adjustments": [],
        "sessions": [
            {
                "KBID": "KB1",
                "KCH": "2151223",
                "KCM": "概率论与数理统计",
                "SKJS": "胡小宁",
                "JXBID": "202620271215122320",
                "KCXZDM_DISPLAY": "必修",
                "SKXQ": 1,
                "KSJC": 5,
                "JSJC": 6,
                "SKZC": "1" * 20,
                "ZCMC": "1-20周",
                "JASMC": "N8101",
            }
        ],
    }

    # 1. Initial sync while ehall fails -> creates ylb-* course and lecture.
    rep1 = sync(kb, _FakeSession(_FakeYlb(ylb_courses, ylb_recs), _FakeEhall(fail=True)), log=lambda m: None)
    assert rep1.courses == 1
    ylb_cid = "2026-2027-1:ylb-2151223"
    lec = kb.q1("SELECT * FROM lectures")
    assert lec["course_id"] == ylb_cid
    assert lec["match_status"] == "unscheduled"
    lid, ldir = lec["id"], lec["dir"]

    # Simulate processed stages, search index, a note, and concepts (one unique, one colliding).
    for st in ("details", "transcript", "visual", "packet"):
        kb.set_stage(lid, st, "done")
    kb.index_replace("transcript", lid, [("[14:05:00] 切比雪夫不等式推导", lid, ylb_cid, None)])
    kb.index_replace("frame", lid, [("[14:06:00] 大数定律定理板书", lid, ylb_cid, None)])
    kb.x(
        "INSERT INTO notes(id,kind,course_id,lecture_id,title,current_version,created_at,updated_at) VALUES(?,?,?,?,?,1,?,?)",
        f"N-{lid}", "lecture", ylb_cid, lid, "大数定律", time.time(), time.time(),
    )
    kb.index_replace("note", f"N-{lid}", [("大数定律与切比雪夫不等式笔记", lid, ylb_cid, None)])
    c_unique = L.ensure_concept(kb, "切比雪夫不等式", ylb_cid, summary="方差控制偏离概率")
    L.link_lecture(kb, c_unique["id"], lid, "14:05:00")
    c_dup = L.ensure_concept(kb, "大数定律", ylb_cid, summary="来自旧概念的摘要", aliases=["LLN"])
    L.link_lecture(kb, c_dup["id"], lid, "14:06:00")
    L.log_event(kb, c_dup["id"], "answered", "correct", "能写出弱大数定律条件")
    kb.x("INSERT INTO materials(id,sha256,filename,kind,title) VALUES('m_c1','shac1','ch5.pdf','pdf','第5章')")
    kb.x("INSERT INTO material_links(material_id,target_type,target_id,role) VALUES('m_c1','concept',?,'slides')", c_dup["id"])

    # Pre-create the official course's colliding concept (with empty summary) to exercise concept merge.
    official_cid = "2026-2027-1:2151223"
    kb.x(
        "INSERT INTO courses(id,term,name,code,teacher,class_ids,profile,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
        official_cid, "2026-2027-1", "概率论与数理统计", "2151223", "胡小宁",
        dumps(["202620271215122320"]), dumps({"subject": "math"}), time.time(), time.time(),
    )
    c_existing = L.ensure_concept(kb, "大数定律", official_cid, summary="")
    kb.db.commit()

    # 2. Subsequent sync with ehall succeeding -> migrates lecture & refs, preserves stages, prunes ylb-*.
    rep2 = sync(kb, _FakeSession(_FakeYlb(ylb_courses, ylb_recs), _FakeEhall(raw=ehall_raw)), log=lambda m: None)
    assert rep2.courses == 1
    assert [r["id"] for r in kb.q("SELECT id FROM courses")] == [official_cid]

    lec2 = kb.q1("SELECT * FROM lectures WHERE id=?", lid)
    assert lec2["course_id"] == official_cid
    assert lec2["dir"] == ldir
    assert lec2["match_status"] == "matched"
    assert {r["stage"]: r["status"] for r in kb.q("SELECT stage, status FROM stages WHERE lecture_id=?", lid)} == {
        "details": "done", "transcript": "done", "visual": "done", "packet": "done",
    }
    assert {r["course_id"] for r in kb.q("SELECT course_id FROM recordings WHERE lecture_id=?", lid)} == {official_cid}
    assert {r["course_id"] for r in kb.q("SELECT course_id FROM search WHERE lecture_id=?", lid)} == {official_cid}
    assert kb.q1("SELECT course_id FROM notes WHERE id=?", f"N-{lid}")["course_id"] == official_cid

    # Concepts: unique moved, duplicate merged with refs/aliases/events/summary/material_links preserved.
    concepts = {r["name"]: r for r in kb.q("SELECT * FROM concepts WHERE course_id=?", official_cid)}
    assert set(concepts) == {"切比雪夫不等式", "大数定律"}
    assert kb.q1("SELECT count(*) AS n FROM concepts WHERE course_id=?", ylb_cid)["n"] == 0
    assert "LLN" in concepts["大数定律"]["aliases"]
    assert concepts["大数定律"]["summary"] == "来自旧概念的摘要"
    assert kb.q1("SELECT count(*) AS n FROM concept_refs WHERE concept_id=? AND lecture_id=?", c_existing["id"], lid)["n"] == 1
    assert kb.q1("SELECT count(*) AS n FROM learning_events WHERE concept_id=?", c_existing["id"])["n"] == 1
    assert kb.q1("SELECT count(*) AS n FROM material_links WHERE target_type='concept' AND target_id=?", c_existing["id"])["n"] == 1
    assert kb.q1("SELECT count(*) AS n FROM material_links WHERE target_type='concept' AND target_id=?", c_dup["id"])["n"] == 0
    assert kb.q("PRAGMA foreign_key_check") == []

    # 3. Third sync while ehall fails again -> reuses existing official course, never spawns ylb-* again.
    rep3 = sync(kb, _FakeSession(_FakeYlb(ylb_courses, ylb_recs), _FakeEhall(fail=True)), log=lambda m: None)
    assert rep3.courses == 1
    assert [r["id"] for r in kb.q("SELECT id FROM courses")] == [official_cid]
    assert kb.q1("SELECT course_id FROM lectures WHERE id=?", lid)["course_id"] == official_cid


def test_prune_keeps_unmatched_or_referenced_ylb_courses(kb):
    import time

    from lectureweaver.sync import _prune_orphan_ylb_courses

    now = time.time()
    # Official course with ylb_course_id='Y1' and class_ids=['C1']
    kb.x(
        "INSERT INTO courses(id,term,name,code,teacher,class_ids,ylb_course_id,profile,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        "2026-2027-1:2151223", "2026-2027-1", "概率论", "2151223", "胡小宁",
        dumps(["C1"]), "Y1", dumps({"subject": "math"}), now, now,
    )
    # 1. Legitimate ylb-only course (not superseded by any official course) -> must stay.
    kb.x(
        "INSERT INTO courses(id,term,name,code,teacher,class_ids,ylb_course_id,profile,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        "2026-2027-1:ylb-ONLY", "2026-2027-1", "全校选修研讨", None, "李老师",
        dumps(["C_ONLY"]), "ONLY", dumps({"subject": "general"}), now, now,
    )
    # 2. Superseded ylb course that still has a course-level material link -> must stay.
    kb.x(
        "INSERT INTO courses(id,term,name,code,teacher,class_ids,ylb_course_id,profile,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        "2026-2027-1:ylb-MAT", "2026-2027-1", "概率论", None, "胡小宁",
        dumps(["C1"]), "Y1", dumps({"subject": "math"}), now, now,
    )
    kb.x("INSERT INTO materials(id,sha256,filename,kind,title) VALUES('m_1','sha1','a.pdf','pdf','a')")
    kb.x("INSERT INTO material_links(material_id,target_type,target_id,role) VALUES('m_1','course','2026-2027-1:ylb-MAT','slides')")
    # 3. Superseded ylb course with a NotebookLM notebook -> must stay.
    kb.x(
        "INSERT INTO courses(id,term,name,code,teacher,class_ids,ylb_course_id,profile,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        "2026-2027-1:ylb-NB", "2026-2027-1", "概率论", None, "胡小宁",
        dumps(["C1"]), "Y1", dumps({"subject": "math"}), now, now,
    )
    kb.x("INSERT INTO nb_notebooks(course_id,backend,notebook_id,title) VALUES('2026-2027-1:ylb-NB','web','nb1','T')")
    # 4. Superseded ylb course with user-configured note_prefs -> must stay.
    kb.x(
        "INSERT INTO courses(id,term,name,code,teacher,class_ids,ylb_course_id,profile,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        "2026-2027-1:ylb-PREF", "2026-2027-1", "概率论", None, "胡小宁",
        dumps(["C1"]), "Y1", dumps({"subject": "math", "note_prefs": "保留推导"}), now, now,
    )
    # 5. Truly orphaned superseded ylb course -> must be pruned.
    kb.x(
        "INSERT INTO courses(id,term,name,code,teacher,class_ids,ylb_course_id,profile,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        "2026-2027-1:ylb-Y1", "2026-2027-1", "概率论", None, "胡小宁",
        dumps(["C1"]), "Y1", dumps({"subject": "math"}), now, now,
    )
    kb.db.commit()

    pruned = _prune_orphan_ylb_courses(kb, "2026-2027-1")
    kb.db.commit()
    assert pruned == 1
    remaining = {r["id"] for r in kb.q("SELECT id FROM courses")}
    assert remaining == {
        "2026-2027-1:2151223",
        "2026-2027-1:ylb-ONLY",
        "2026-2027-1:ylb-MAT",
        "2026-2027-1:ylb-NB",
        "2026-2027-1:ylb-PREF",
    }
    assert kb.q("PRAGMA foreign_key_check") == []


def test_build_lectures_never_downgrades_official_course_to_ylb(kb):
    cid = make_course(kb, cid="2026-2027-1:1234567", code="1234567")
    add_tt(kb, cid, 2, 3, 4)
    add_rec(kb, cid, "a", "2026-10-20 10:09:00", "2026-10-20 10:55:00", 3, "G1")
    build_lectures(kb, "2026-2027-1", CAL)
    lid = kb.q1("SELECT id FROM lectures")["id"]
    assert tuple(kb.q1("SELECT course_id, match_status FROM lectures WHERE id=?", lid)) == (cid, "matched")

    # Even if a ylb-* duplicate appears later and a recording regresses to it,
    # keep the official course, periods, match_status, and heal recordings.course_id.
    ylb_cid = make_course(kb, cid="2026-2027-1:ylb-1234567", code=None)
    kb.x("UPDATE recordings SET course_id=? WHERE id='a'", ylb_cid)
    kb.db.commit()
    build_lectures(kb, "2026-2027-1", CAL)
    row = kb.q1("SELECT course_id, match_status, start_period, end_period FROM lectures WHERE id=?", lid)
    assert (row["course_id"], row["match_status"], row["start_period"], row["end_period"]) == (cid, "matched", 3, 4)
    assert kb.q1("SELECT course_id FROM recordings WHERE id='a'")["course_id"] == cid
    assert kb.q1("SELECT id FROM courses WHERE id=?", ylb_cid) is None


def test_partial_group_migration_keeps_all_periods_and_aligns_recordings(kb):
    official_cid = make_course(kb, cid="2026-2027-1:2151223", name="概率论", code="2151223")
    ylb_cid = make_course(kb, cid="2026-2027-1:ylb-2151223", name="概率论", code=None)
    add_tt(kb, official_cid, 1, 5, 6)
    add_rec(kb, ylb_cid, "r5", "2026-12-07 13:59:00", "2026-12-07 14:44:00", 5, "G_SPLIT", week="14")
    add_rec(kb, ylb_cid, "r6", "2026-12-07 14:54:00", "2026-12-07 15:39:00", 6, "G_SPLIT", week="14")
    build_lectures(kb, "2026-2027-1", CAL)
    lid = kb.q1("SELECT id FROM lectures WHERE platform_group='G_SPLIT'")["id"]

    # Only r5 moved to the official course while r6 is still tagged with ylb_cid.
    kb.x("UPDATE recordings SET course_id=? WHERE id='r5'", official_cid)
    kb.db.commit()
    build_lectures(kb, "2026-2027-1", CAL)

    lec = kb.q1("SELECT * FROM lectures WHERE id=?", lid)
    assert (lec["course_id"], lec["match_status"]) == (official_cid, "matched")
    assert (lec["start_period"], lec["end_period"], lec["start_time"], lec["end_time"]) == (5, 6, "13:59", "15:39")
    assert {r["course_id"] for r in kb.q("SELECT course_id FROM recordings WHERE lecture_id=?", lid)} == {official_cid}
    assert kb.q1("SELECT id FROM courses WHERE id=?", ylb_cid) is None


def test_shared_concept_only_moves_when_all_ylb_lectures_migrate(kb):
    from lectureweaver import learning as L

    official_cid = make_course(kb, cid="2026-2027-1:1234567", code="1234567")
    ylb_cid = make_course(kb, cid="2026-2027-1:ylb-1234567", code=None)
    add_tt(kb, official_cid, 2, 3, 4)
    add_rec(kb, ylb_cid, "r1", "2026-10-20 10:09:00", "2026-10-20 10:55:00", 3, "G1")
    add_rec(kb, ylb_cid, "r2", "2026-10-27 10:09:00", "2026-10-27 10:55:00", 3, "G2")
    build_lectures(kb, "2026-2027-1", CAL)
    l1 = kb.q1("SELECT id FROM lectures WHERE platform_group='G1'")["id"]
    l2 = kb.q1("SELECT id FROM lectures WHERE platform_group='G2'")["id"]

    c = L.ensure_concept(kb, "马尔可夫链", ylb_cid)
    L.link_lecture(kb, c["id"], l1, "10:15:00")
    L.link_lecture(kb, c["id"], l2, "10:15:00")

    # Migrate only G1 first: shared concept must stay on ylb_cid (G2 still references it), ylb_cid not pruned.
    kb.x("UPDATE recordings SET course_id=? WHERE id='r1'", official_cid)
    kb.db.commit()
    build_lectures(kb, "2026-2027-1", CAL)
    assert kb.q1("SELECT course_id FROM lectures WHERE id=?", l1)["course_id"] == official_cid
    assert kb.q1("SELECT course_id FROM lectures WHERE id=?", l2)["course_id"] == ylb_cid
    assert kb.q1("SELECT course_id FROM concepts WHERE id=?", c["id"])["course_id"] == ylb_cid
    assert kb.q1("SELECT id FROM courses WHERE id=?", ylb_cid) is not None

    # Migrate G2 as well: now shared concept moves to official_cid and ylb_cid is pruned.
    kb.x("UPDATE recordings SET course_id=? WHERE id='r2'", official_cid)
    kb.db.commit()
    build_lectures(kb, "2026-2027-1", CAL)
    assert kb.q1("SELECT course_id FROM lectures WHERE id=?", l2)["course_id"] == official_cid
    assert kb.q1("SELECT course_id FROM concepts WHERE id=?", c["id"])["course_id"] == official_cid
    assert kb.q1("SELECT id FROM courses WHERE id=?", ylb_cid) is None
