-- Security hardening from the 2026-12-10 pre-pitch audit (AUDIT_2026-12-10_KSTI.md).
-- The frontend never reads/writes these tables directly (all via the backend's
-- service_role client, which bypasses RLS), so these only remove client-side access.

begin;

-- 1. Signup could self-assign role=admin via user metadata. Only student/teacher may be requested.
create or replace function public.handle_new_user()
 returns trigger
 language plpgsql
 security definer
 set search_path to 'public'
as $function$
BEGIN
  INSERT INTO public.profiles (id, full_name, role, school, grade)
  VALUES (
    NEW.id,
    COALESCE(NEW.raw_user_meta_data->>'full_name', ''),
    CASE WHEN NEW.raw_user_meta_data->>'role' = 'teacher' THEN 'teacher' ELSE 'student' END,
    NEW.raw_user_meta_data->>'school',
    NEW.raw_user_meta_data->>'grade'
  )
  ON CONFLICT (id) DO NOTHING;
  RETURN NEW;
END;
$function$;

drop policy if exists profiles_insert_own on public.profiles;
create policy profiles_insert_own on public.profiles for insert
  with check (auth.uid() = id and role in ('student', 'teacher'));

-- 2. Teachers could read every student's records; scope to their own class members.
drop policy if exists event_logs_select_teacher on public.event_logs;
create policy event_logs_select_teacher on public.event_logs for select to authenticated
  using (public.is_my_student(student_id) or public.is_admin());

drop policy if exists mastery_select_teacher on public.dskp_mastery;
create policy mastery_select_teacher on public.dskp_mastery for select to authenticated
  using (public.is_my_student(student_id) or public.is_admin());

drop policy if exists atasks_select_teacher on public.assigned_tasks;
create policy atasks_select_teacher on public.assigned_tasks for select to authenticated
  using (public.is_my_student(student_id) or public.is_admin());

drop policy if exists teacher_admin_all_plans on public.remediation_plans;
create policy teacher_admin_all_plans on public.remediation_plans for all to authenticated
  using (public.is_my_student(student_id) or public.is_admin())
  with check (public.is_my_student(student_id) or public.is_admin());

drop policy if exists students_own_game_scores on public.game_scores;
create policy students_own_game_scores on public.game_scores for all
  using (student_id = auth.uid() or public.is_my_student(student_id) or public.is_admin())
  with check (student_id = auth.uid() or public.is_my_student(student_id) or public.is_admin());

-- 3. Students could write their own mastery, coins, plans and attempt logs. Read-only now;
--    the backend (service_role) is the only writer.
drop policy if exists mastery_upsert_own on public.dskp_mastery;
drop policy if exists event_logs_insert_own on public.event_logs;

drop policy if exists student_own_coins on public.coin_transactions;
create policy student_own_coins on public.coin_transactions for select
  using (student_id = auth.uid());

drop policy if exists student_own_plan on public.remediation_plans;
create policy student_own_plan on public.remediation_plans for select
  using (auth.uid() = student_id);

-- 4. increment_mastery (SECURITY DEFINER) was callable by anyone, even logged out, for any student.
revoke execute on function public.increment_mastery(uuid, text, text, double precision, timestamptz, timestamptz)
  from public, anon, authenticated;
grant execute on function public.increment_mastery(uuid, text, text, double precision, timestamptz, timestamptz)
  to service_role;
alter function public.increment_mastery(uuid, text, text, double precision, timestamptz, timestamptz)
  set search_path = public;

revoke execute on function public.handle_new_user() from public, anon, authenticated;

commit;
