from django.db import models


class Order(models.Model):
    patient_name = models.CharField(max_length=200)
    mrn = models.CharField(max_length=20)
    primary_diagnosis = models.CharField(max_length=200)
    medication = models.CharField(max_length=200)
    dose = models.CharField(max_length=100)
    medical_record = models.TextField()

    care_plan = models.TextField(blank=True)
    model_used = models.CharField(max_length=100, blank=True)
    prompt_version = models.CharField(max_length=50, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.mrn} {self.medication}"
