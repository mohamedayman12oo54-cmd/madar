"""Rate limits for the teacher's exam tools. The rate sits on the class, so no deployment setting is needed."""
from accounts.throttles import UserRateThrottle


class ExamImageUploadThrottle(UserRateThrottle):
    scope = "exam-image"
    rate = "300/hour"


class ExamToolsThrottle(UserRateThrottle):
    """Copying, reminding and exporting."""

    scope = "exam-tools"
    rate = "120/hour"
