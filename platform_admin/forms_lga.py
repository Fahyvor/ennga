from django import forms
from utility.models import City, Country, GeoPoliticalZone, State, Tribe


class LocalGovernmentForm(forms.ModelForm):
    """Form for creating and editing Local Government Areas (City records)."""

    name = forms.CharField(
        label='Local Government (LGA) Name',
        max_length=255,
        widget=forms.TextInput(attrs={
            'class': 'form-control form-control-modern',
            'id': 'id_lga_name',
            'placeholder': 'e.g. Enugu North, Obio-Akpor, Surulere',
            'required': 'required',
        }),
    )
    state = forms.ModelChoiceField(
        label='State',
        empty_label='-- Select State (unassigned / incomplete if blank) --',
        queryset=State.objects.filter(is_deleted=False).order_by('name'),
        required=False,
        widget=forms.Select(attrs={
            'class': 'form-control form-control-modern',
            'id': 'id_lga_state',
        }),
    )
    geo_political_zone = forms.ModelChoiceField(
        label='Geo-Political Zone',
        empty_label='-- Auto-assigned from State --',
        queryset=GeoPoliticalZone.objects.filter(is_deleted=False).order_by('name'),
        required=False,
        widget=forms.Select(attrs={
            'class': 'form-control form-control-modern',
            'id': 'id_lga_geo_zone',
        }),
    )
    tribe = forms.ModelChoiceField(
        label='Primary Tribe (optional)',
        empty_label='-- Select Tribe (optional) --',
        queryset=Tribe.objects.filter(is_deleted=False).order_by('name'),
        required=False,
        widget=forms.Select(attrs={
            'class': 'form-control form-control-modern',
            'id': 'id_lga_tribe',
        }),
    )
    country = forms.ModelChoiceField(
        label='Country',
        empty_label='-- Auto-assigned (Nigeria) --',
        queryset=Country.objects.filter(is_deleted=False).order_by('name'),
        required=False,
        widget=forms.Select(attrs={
            'class': 'form-control form-control-modern',
            'id': 'id_lga_country',
        }),
    )

    class Meta:
        model = City
        fields = ('name', 'state', 'geo_political_zone', 'tribe', 'country')

    def clean_name(self):
        raw_name = self.cleaned_data.get('name', '')
        cleaned_name = ' '.join(raw_name.strip().split())
        if not cleaned_name:
            raise forms.ValidationError('Local Government name is required.')
        return cleaned_name

    def clean(self):
        cleaned_data = super().clean()
        name = cleaned_data.get('name')
        state = cleaned_data.get('state')

        if name:
            dup_qs = City.objects.filter(name__iexact=name, is_deleted=False)
            if state:
                dup_qs = dup_qs.filter(state=state)
            else:
                dup_qs = dup_qs.filter(state__isnull=True)
            if self.instance.pk:
                dup_qs = dup_qs.exclude(pk=self.instance.pk)
            existing = dup_qs.first()
            if existing:
                scope_label = state.name if state else 'Unassigned State'
                self.add_error(
                    'name',
                    f"A Local Government named '{existing.name}' already exists in {scope_label}."
                )

        if state:
            if not cleaned_data.get('geo_political_zone') and state.geo_political_zone:
                cleaned_data['geo_political_zone'] = state.geo_political_zone
            if not cleaned_data.get('country') and state.country:
                cleaned_data['country'] = state.country

        if not cleaned_data.get('country'):
            cleaned_data['country'] = Country.my_objects.first() or Country.objects.first()

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        if instance.state:
            if not instance.geo_political_zone and instance.state.geo_political_zone:
                instance.geo_political_zone = instance.state.geo_political_zone
            if not instance.country and instance.state.country:
                instance.country = instance.state.country
        if not instance.country:
            instance.country = Country.my_objects.first() or Country.objects.first()
        if commit:
            instance.save()
            self.save_m2m()
        return instance
