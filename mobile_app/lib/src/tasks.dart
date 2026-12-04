const studyAndGitlab = {"university", "gitlab"};

bool isStudyOrGitlab(Map<String, Object?> task) {
  return studyAndGitlab.contains(task["source"]);
}
